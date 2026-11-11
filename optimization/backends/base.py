"""The ONE seam between the optimization engine and the machine that does the work.

To use the module in another pipeline, subclass Backend and implement these methods (or reuse backends/plain.py as a template).
A *ticket* is a small JSON-serialisable dict that identifies a submitted piece of work; the engine stores tickets in its state file, so a
campaign survives restarts. Everything else in the package is pure Python with no knowledge of SLURM, ssh or this repository.
"""

PENDING, RUNNING, COMPLETED, FAILED = "PENDING", "RUNNING", "COMPLETED", "FAILED"


class Backend:
    #: when True, submit_* must NOT start anything; return {"dry": True, "desc": "..."} so the engine prints the plan and keeps its state
    dry_run = True

    def submit_design(self, spec):
        """spec: label, pdb (local path of the complex, chains renumbered 1..n), stem, chain, fixed_json (local path, ProteinMPNN
        fixed_positions_jsonl), num_seqs, temp, seed, soluble, backbone_noise.  Output must be retrievable by fetch_design."""
        raise NotImplementedError

    def submit_predict(self, spec):
        """spec: label, predictor ('af3'|'alphafast'|'esmfold2'), inputs_dir (local; <design>/<design>_<target>.json files),
        targets (config list; a target may carry msa_data_json, a cached AF3 MSA), designs (ids in this chunk), num_samples, binder_chain."""
        raise NotImplementedError

    def submit_score(self, spec):
        """spec: label, predictor, predict_tickets, binder_chain, targets {name: [chain ids]}. Runs optimization/score_models.py semantics."""
        raise NotImplementedError

    def poll(self, ticket):
        """-> PENDING | RUNNING | COMPLETED | FAILED"""
        raise NotImplementedError

    def fetch_design(self, ticket):
        """-> ProteinMPNN FASTA text (record 0 = the native input)"""
        raise NotImplementedError

    def fetch_scores(self, ticket):
        """-> list of dict rows with the score_models.py columns (design, target, ipsae, pdockq, iptm, ptm, pair_iptm, plddt, iface_plddt ...)"""
        raise NotImplementedError

    def fetch_model(self, predict_ticket, design_id, target, dest):
        """Copy the best model of one design/target next to `dest` (a path WITHOUT extension) and return the real path, with its .cif or
        .pdb extension (the engine picks the parser from it). Return None when the model is unavailable."""
        raise NotImplementedError
