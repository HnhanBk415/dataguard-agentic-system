CREATE TABLE run_inputs (
    run_id TEXT PRIMARY KEY REFERENCES workflow_runs(run_id),
    request_json TEXT NOT NULL CHECK(json_valid(request_json)),
    snapshot_json TEXT NOT NULL CHECK(json_valid(snapshot_json))
);
CREATE TABLE run_revisions (
    run_id TEXT NOT NULL REFERENCES workflow_runs(run_id),
    revision INTEGER NOT NULL,
    plan_json TEXT NOT NULL,
    decision_json TEXT NOT NULL,
    simulation_json TEXT,
    PRIMARY KEY (run_id, revision)
);
