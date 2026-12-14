"""Run from the repository root: python -m research.run <stage>."""
import argparse
import csv
import hashlib
import importlib.metadata as md
import json
import os
import platform
from collections import Counter
from pathlib import Path
from time import perf_counter

import numpy as np
from sklearn.cluster import AgglomerativeClustering, DBSCAN, KMeans
from sklearn.metrics import adjusted_rand_score, silhouette_score
from sklearn.metrics.pairwise import cosine_distances
from threadpoolctl import threadpool_limits

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'datasets'
OUT = ROOT / 'results'
SEEDS = (0, 1, 2, 3, 4)
METHODS = ('K-Means', 'Agglomerative', 'DBSCAN')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def write_csv(path, rows):
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def load(name):
    with (DATA / f'{name}.csv').open(encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == {'calibration': 100, 'evaluation': 300}[name]
    assert all(all(r[k].strip() for k in ('id', 'word', 'translation', 'category')) for r in rows)
    assert len({r['word'].casefold() for r in rows}) == len(rows)
    assert len({r['id'] for r in rows}) == len(rows)
    assert len(Counter(r['category'] for r in rows)) == 10
    assert set(Counter(r['category'] for r in rows).values()) == {len(rows)//10}
    return rows


def audit():
    a, b = load('calibration'), load('evaluation')
    assert not ({r['word'].casefold() for r in a} & {r['word'].casefold() for r in b})
    assert not ({r['id'] for r in a} & {r['id'] for r in b})
    assert {r['category'] for r in a} == {r['category'] for r in b}
    print('Dataset audit: 100 + 300 words, 10 categories, no exact duplicates.')


def split_noise(labels):
    labels = np.asarray(labels, dtype=int).copy()
    next_label = max(-1, int(labels.max())) + 1
    for i in np.flatnonzero(labels == -1):
        labels[i] = next_label
        next_label += 1
    return labels


def check_vectors(x, dimensions):
    assert x.ndim == 2 and x.shape[1] == dimensions
    assert np.isfinite(x).all()
    np.testing.assert_allclose(np.linalg.norm(x, axis=1), 1, atol=1e-5)
    d = cosine_distances(x)
    np.testing.assert_allclose(d, d.T, atol=1e-7)
    np.testing.assert_allclose(np.diag(d), 0, atol=1e-7)
    assert d.min() >= -1e-7 and d.max() <= 2 + 1e-7
    np.testing.assert_allclose(d, 1 - x @ x.T, atol=1e-5)
    return d


def fit(method, params, x, seed=0):
    if method == 'K-Means':
        model = KMeans(n_clusters=params['k'], n_init=10, random_state=seed, algorithm='lloyd')
    elif method == 'Agglomerative':
        model = AgglomerativeClustering(n_clusters=None, distance_threshold=params['threshold'], metric='cosine', linkage='average')
    elif method == 'DBSCAN':
        model = DBSCAN(eps=params['eps'], min_samples=params['min_samples'], metric='cosine')
    else:
        raise ValueError(method)
    start = perf_counter()
    labels = model.fit_predict(x)
    return labels, (perf_counter() - start) * 1000


def metrics(y, raw, distances):
    labels = split_noise(raw)
    counts = Counter(labels)
    k = len(counts)
    return {'ari': float(adjusted_rand_score(y, labels)),
            'silhouette': float(silhouette_score(distances, labels, metric='precomputed')) if 1 < k < len(y) else None,
            'coverage': sum(n for n in counts.values() if n >= 2) / len(y),
            'clusters': k, 'non_singleton_clusters': sum(n >= 2 for n in counts.values()),
            'noise': int(np.sum(np.asarray(raw) == -1))}


def mean(values):
    return float(np.mean(values)) if values else None


def assess(method, params, x, y, distances):
    # Five measured runs for each method. Only K-Means has random initialisation.
    runs = []
    for seed in SEEDS:
        raw, elapsed = fit(method, params, x, seed)
        runs.append(dict(seed=seed if method == 'K-Means' else None, time_ms=elapsed,
                         raw_labels=raw.tolist(), **metrics(y, raw, distances)))
    row = {'method': method, 'params': json.dumps(params, sort_keys=True),
           'ari': mean([r['ari'] for r in runs]),
           'ari_sd': float(np.std([r['ari'] for r in runs], ddof=0)),
           'silhouette': mean([r['silhouette'] for r in runs if r['silhouette'] is not None]),
           'silhouette_defined_runs': sum(r['silhouette'] is not None for r in runs),
           'coverage': mean([r['coverage'] for r in runs]),
           'time_ms_median': float(np.median([r['time_ms'] for r in runs])),
           'clusters_mean': mean([r['clusters'] for r in runs]),
           'non_singleton_clusters_mean': mean([r['non_singleton_clusters'] for r in runs]),
           'noise_mean': mean([r['noise'] for r in runs])}
    return row, runs


def candidates(method):
    if method == 'K-Means':
        return [{'k': k} for k in range(2, 21)]
    if method == 'Agglomerative':
        return [{'threshold': i/100} for i in range(20, 96, 5)]
    return [{'eps': i/100, 'min_samples': m} for i in range(15, 81, 5) for m in (2, 3, 4, 5)]


def rank(row):
    # Predeclared selection: ARI first; ties to 1e-10 -> silhouette, coverage, then parameter string.
    # Timing not used to break calibration ties, because of timing noise.
    return (-round(row['ari'], 10), -(row['silhouette'] if row['silhouette'] is not None else -2),
            -row['coverage'], row['params'])


def verify():
    x = np.array([[1,0],[.96,.28],[0,1],[-.6,.8]], dtype=float)
    y = [0,0,1,1]
    d = check_vectors(x, 2)
    expected = np.array([[0,.04,1,1.6],[.04,0,.72,1.352],[1,.72,0,.2],[1.6,1.352,.2,0]])
    np.testing.assert_allclose(d, expected, atol=1e-10)
    np.testing.assert_allclose(d[:2,2:].mean(), 1.168)
    k = KMeans(n_clusters=2, init=x[[0,2]], n_init=1, algorithm='lloyd').fit(x)
    np.testing.assert_allclose(k.cluster_centers_, [[.98,.14],[-.3,.9]])
    assert adjusted_rand_score(y,k.labels_) == 1
    for method, params in [('Agglomerative',{'threshold':.5}),('DBSCAN',{'eps':.5,'min_samples':2})]:
        raw,_ = fit(method, params, x)
        assert metrics(y,raw,d)['ari'] == 1
    assert len(set(split_noise([-1,-1,0,0]))) == 3
    assert metrics(y,[-1,-1,-1,-1],d)['coverage'] == 0
    assert metrics(y,[-1,-1,-1,-1],d)['silhouette'] is None
    dump(OUT/'verification.json', {'distance_matrix':d.tolist(),'average_linkage':float(d[:2,2:].mean()),'kmeans_centers':k.cluster_centers_.tolist(),'expected_labels':y,'all_three_ari':1,'scikit_learn':md.version('scikit-learn')})
    print('Control example: PASS for all three methods.')


def embed(name, rows):
    from backend.embeddings import get_embeddings, get_model, MODEL_NAME, MODEL_REVISION
    import torch
    torch.set_num_threads(2)
    t = perf_counter(); get_model(); load_ms = (perf_counter()-t)*1000
    t = perf_counter(); x = np.asarray(get_embeddings([r['word'] for r in rows]), dtype=np.float64); encode_ms=(perf_counter()-t)*1000
    assert x.shape == (len(rows), 384)
    d = check_vectors(x,384)
    np.save(OUT/f'{name}_embeddings.npy',x)
    np.save(OUT/f'{name}_distances.npy',d)
    dump(OUT/f'{name}_metadata.json', {'model':MODEL_NAME,'revision':MODEL_REVISION,'dataset_sha256':digest(DATA/f'{name}.csv'), 'shape':list(x.shape),'model_load_ms':load_ms,'encode_ms':encode_ms,'norm_max_error':float(np.max(np.abs(np.linalg.norm(x,axis=1)-1))), 'platform':platform.platform(),'processor':platform.processor(),'cpu_count':os.cpu_count(),'python':platform.python_version(),'threads':2,'versions':{p:md.version(p) for p in ['numpy','scikit-learn','torch','sentence-transformers','scipy']}})
    return x,[r['category'] for r in rows],d


def calibration():
    rows=load('calibration'); x,y,d=embed('calibration',rows)
    selected={}; summaries=[]; details=[]
    for method in METHODS:
        local=[]
        for params in candidates(method):
            row,runs=assess(method,params,x,y,d); local.append(row); details.append({'method':method,'params':params,'runs':runs})
        best=min(local,key=rank); selected[method]=json.loads(best['params']); summaries+=local
        print(method,selected[method],f"ARI={best['ari']:.4f}",flush=True)
    write_csv(OUT/'calibration_grid.csv',summaries)
    dump(OUT/'calibration_runs.json',details)
    dump(OUT/'selected_params.json',{'calibration_sha256':digest(DATA/'calibration.csv'),'evaluation_sha256':digest(DATA/'evaluation.csv'),'script_sha256':digest(Path(__file__)),'parameters':selected})


def evaluation():
    locked=json.loads((OUT/'selected_params.json').read_text(encoding='utf-8'))
    for name in ('calibration','evaluation'):
        if locked[f'{name}_sha256'] != digest(DATA/f'{name}.csv'):
            raise ValueError('Dataset changed since calibration; stop and review protocol.')
    if locked['script_sha256'] != digest(Path(__file__)):
        raise ValueError('Experiment code changed since calibration.')
    rows=load('evaluation'); x,y,d=embed('evaluation',rows)
    summaries=[]; details=[]; assignments=[]
    for method in METHODS:
        params=locked['parameters'][method]; row,runs=assess(method,params,x,y,d)
        summaries.append(row); details.append({'method':method,'params':params,'runs':runs})
        for run_idx,run in enumerate(runs,1):
            labels=split_noise(run['raw_labels'])
            for r,raw,label in zip(rows,run['raw_labels'],labels):
                assignments.append(dict(method=method,run=run_idx,seed=run['seed'],**r,raw_label=raw,cluster=int(label)))
        print(method,f"ARI={row['ari']:.4f}; coverage={row['coverage']:.1%}; median={row['time_ms_median']:.3f} ms",flush=True)
    write_csv(OUT/'evaluation_summary.csv',summaries)
    write_csv(OUT/'evaluation_assignments.csv',assignments)
    dump(OUT/'evaluation_runs.json',details)


def main():
    parser=argparse.ArgumentParser(); parser.add_argument('stage',choices=['audit','verify','calibrate','evaluate']); args=parser.parse_args()
    OUT.mkdir(exist_ok=True)
    with threadpool_limits(limits=2):
        audit()
        if args.stage=='verify': verify()
        elif args.stage=='calibrate': calibration()
        elif args.stage=='evaluate': evaluation()


if __name__=='__main__': main()
