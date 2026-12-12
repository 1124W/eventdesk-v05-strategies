"""Export a trusted, locally trained CodeXQuant bundle and verify it against sklearn."""
import argparse
import hashlib
import json
import sqlite3
import sys
from pathlib import Path


def export(predictor):
    manifest = predictor.manifest
    output = {k: manifest[k] for k in ("rule_id", "threshold", "features", "model_version",
                                       "training_cutoff_ms", "sklearn_version")}
    output.update(max_age_days=predictor.max_model_age_days, models={})
    for symbol, members in predictor.models.items():
        scaler, logistic = members["logistic_1m"].steps
        scaler, logistic = scaler[1], logistic[1]
        gbm = members["gbm_deeper_5m"]
        trees = []
        for stage in gbm._predictors:
            if len(stage) != 1:
                raise ValueError("Expected one binary additive tree per iteration")
            tree = []
            for node in stage[0].nodes:
                if node["is_categorical"]:
                    raise ValueError("Categorical splits are unsupported")
                tree.append([float(node["value"])] if node["is_leaf"] else
                            [int(node["feature_idx"]), float(node["num_threshold"]),
                             int(node["left"]), int(node["right"])])
            trees.append(tree)
        output["models"][symbol] = {
            "logistic": {"coef": logistic.coef_[0].tolist(), "mean": scaler.mean_.tolist(),
                         "scale": scaler.scale_.tolist(), "intercept": float(logistic.intercept_[0])},
            "gbm": {"baseline": float(gbm._baseline_prediction.item()), "trees": trees},
            "original_sha256": {name: meta["sha256"] for name, meta in manifest["models"][symbol]["members"].items()},
        }
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "bundle", "history", "arc_root", "output"):
        parser.add_argument("--"+name.replace("_", "-"), type=Path, required=True)
    args = parser.parse_args()
    sys.path[:0] = [str(args.source.resolve()), str(args.arc_root.resolve())]
    from live.consensus import ConsensusPredictor, decision as old_decision
    from consensus30.model import decision, score
    import numpy as np
    from threadpoolctl import threadpool_limits

    original = ConsensusPredictor(args.bundle)
    model = export(original)
    db = sqlite3.connect(args.history.resolve().as_uri()+"?mode=ro", uri=True)
    parity = {}
    try:
        with threadpool_limits(limits=1):
            for symbol, members in original.models.items():
                # Both recent out-of-training observations and earlier training rows.
                query = ("SELECT features_json FROM feature_history WHERE symbol=? "
                         "AND signal_ms {} ? ORDER BY signal_ms DESC LIMIT 1024")
                raw = [json.loads(row[0]) for op in (">=", "<") for row in
                       db.execute(query.format(op), (symbol, model["training_cutoff_ms"]))]
                vectors = [v if isinstance(v, list) else [v[k] for k in model["features"]] for v in raw]
                if len(vectors) < 1024:
                    raise ValueError("Insufficient recorded rows for export verification")
                official = np.column_stack([members[name].predict_proba(vectors)[:, 1]
                                            for name in ("logistic_1m", "gbm_deeper_5m")])
                port = np.asarray([score(model["models"][symbol], v) for v in vectors])
                error = float(np.abs(official-port).max())
                if error > 1e-12:
                    raise ValueError(f"{symbol} scores disagree: {error}")
                for (left,right), (lr,gbm) in zip(port, official):
                    previous = old_decision({"logistic_1m":lr,"gbm_deeper_5m":gbm},model["training_cutoff_ms"])
                    if decision(left,right)[1] != previous["reason"]:
                        raise ValueError("Decision gate differs")
                parity[symbol] = {"rows":len(vectors),"max_score_error":error}
    finally:
        db.close()
    model["export_verification"] = parity
    model["source_manifest_sha256"] = hashlib.sha256((args.bundle/"manifest.json").read_bytes()).hexdigest()
    args.output.write_text(json.dumps(model,separators=(",",":"),allow_nan=False)+"\n",encoding="utf-8")
    print(json.dumps(parity))


if __name__ == "__main__":
    main()
