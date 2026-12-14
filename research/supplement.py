"""Exploratory follow-up on frozen evaluation embeddings; no model download."""
import json
import platform
from pathlib import Path
from time import perf_counter
import importlib.metadata as md
import numpy as np
from threadpoolctl import threadpool_limits
from . import run as base

OUT = base.ROOT / 'supplement_results'
COUNTS = (3, 5, 10)
SIZES = (50, 100, 150, 200, 300)
AUTO = 'K-Means (auto K)'


def load_frozen():
    base.audit()
    locked = json.loads((base.OUT/'selected_params.json').read_text(encoding='utf-8'))
    for name in ('calibration', 'evaluation'):
        if base.digest(base.DATA/f'{name}.csv') != locked[f'{name}_sha256']:
            raise ValueError('Dataset changed since calibration.')
    if base.digest(Path(base.__file__)) != locked['script_sha256']:
        raise ValueError('Original run.py changed.')
    meta = json.loads((base.OUT/'evaluation_metadata.json').read_text(encoding='utf-8'))
    if meta['dataset_sha256'] != locked['evaluation_sha256']:
        raise ValueError('Evaluation embeddings belong to a different dataset.')
    rows = base.load('evaluation')
    x = np.load(base.OUT/'evaluation_embeddings.npy', allow_pickle=False)
    assert x.shape == (len(rows), 384)
    d = base.check_vectors(x, 384)
    np.testing.assert_allclose(d, np.load(base.OUT/'evaluation_distances.npy', allow_pickle=False), atol=1e-7)
    y = np.array([r['category'] for r in rows])
    groups = {c: np.flatnonzero(y == c) for c in sorted(set(y))}
    return rows, x, d, y, groups, locked, meta


def sample(groups, categories, total, seed):
    rng = np.random.default_rng(seed)
    assert total % len(categories) == 0
    ids = np.concatenate([rng.choice(groups[c], total//len(categories), replace=False) for c in categories])
    rng.shuffle(ids)
    return ids


def auto_k(x, d):
    # Selection uses only embeddings, not gold labels or their count.
    start = perf_counter(); scores = []
    for k in range(2, min(20, len(x)-1)+1):
        raw, _ = base.fit('K-Means', {'k': k}, x, seed=0)
        if 1 < len(set(raw)) < len(x):
            score = float(base.silhouette_score(d, raw, metric='precomputed'))
            scores.append({'k': k, 'silhouette': score})
    if not scores:
        raise ValueError('No defined silhouette for K selection.')
    best = min(scores, key=lambda r: (-r['silhouette'], r['k']))
    return best['k'], (perf_counter()-start)*1000, scores


def evaluate_sample(x, y, d, params, adaptive):
    variants = [(m, m, params[m], 0.0, []) for m in base.METHODS]
    if adaptive:
        k, elapsed, scores = auto_k(x, d)
        variants.append((AUTO, 'K-Means', {'k': k}, elapsed, scores))
    for label, method, p, selection_ms, scores in variants:
        summary, runs = base.assess(method, p, x, y.tolist(), d)
        yield (dict(summary, method=label, selected_k=p.get('k'), selection_ms=selection_ms,
                    total_ms_median=summary['time_ms_median']+selection_ms), runs, scores)


def aggregate(rows):
    out = []
    for value in sorted({r['value'] for r in rows}):
        for method in (*base.METHODS, AUTO):
            rr = [r for r in rows if r['value'] == value and r['method'] == method]
            if not rr: continue
            out.append({'value': value, 'method': method, 'subsets': len(rr),
                        'ari_mean': base.mean([r['ari'] for r in rr]),
                        'ari_sd_between_subsets': float(np.std([r['ari'] for r in rr])),
                        'silhouette_mean': base.mean([r['silhouette'] for r in rr if r['silhouette'] is not None]),
                        'coverage_mean': base.mean([r['coverage'] for r in rr]),
                        'clusters_mean': base.mean([r['clusters_mean'] for r in rr]),
                        'time_ms_median': float(np.median([r['time_ms_median'] for r in rr])),
                        'selection_ms_median': float(np.median([r['selection_ms'] for r in rr])),
                        'total_ms_median': float(np.median([r['total_ms_median'] for r in rr])),
                        'selected_k_values': ';'.join(str(r['selected_k']) for r in rr if r['selected_k'] is not None)})
    return out


def main():
    OUT.mkdir(exist_ok=True)
    with threadpool_limits(limits=2):
        rows, x, d, y, groups, locked, meta = load_frozen()
        params = locked['parameters']; categories = list(groups)
        for method in base.METHODS: base.fit(method, params[method], x, 0)
        details = []
        for kind, values in [('categories', COUNTS), ('size', SIZES)]:
            summaries = []
            for value in values:
                reps = 1 if kind == 'size' and value == len(x) else 5
                for rep in range(reps):
                    seed = (10000 if kind == 'categories' else 20000) + value*10 + rep
                    if kind == 'categories':
                        cats = sorted(np.random.default_rng(seed).choice(categories, value, replace=False).tolist())
                        n = 90
                    else:
                        cats = categories; n = value
                    ix = sample(groups, cats, n, seed+100000)
                    for summary, runs, scores in evaluate_sample(x[ix], y[ix], d[np.ix_(ix,ix)], params, kind=='categories'):
                        row = dict(experiment=kind, value=value, subset=rep+1, sampling_seed=seed+100000,
                                   n=n, reference_categories=len(cats), **summary)
                        summaries.append(row)
                        details.append({'summary':row, 'word_ids':[rows[i]['id'] for i in ix],
                                        'categories':cats, 'runs':runs, 'auto_k_scores':scores})
                print(f'{kind}: {value} done', flush=True)
            base.write_csv(OUT/f'{kind}_subsets.csv', summaries)
            base.write_csv(OUT/f'{kind}_summary.csv', aggregate(summaries))
        base.dump(OUT/'details.json', details)
        base.dump(OUT/'metadata.json', {'protocol':'exploratory reuse of original evaluation set; not an independent test',
                    'frozen_parameters':params, 'source_metadata':meta,
                    'evaluation_embeddings_sha256':base.digest(base.OUT/'evaluation_embeddings.npy'),
                    'supplement_script_sha256':base.digest(Path(__file__)), 'python':platform.python_version(),
                    'platform':platform.platform(),'processor':platform.processor(),'threads':2,
                    'versions':{p:md.version(p) for p in ['numpy','scikit-learn','scipy']},
                    'category_counts':COUNTS, 'category_sample_size':90,'sizes':SIZES,'subset_repeats':5,
                    'timing':'median of subset medians of five fit_predict calls; no embeddings or quality metrics; auto K selection measured separately'})
    print(f'Results saved to {OUT}')


if __name__ == '__main__': main()
