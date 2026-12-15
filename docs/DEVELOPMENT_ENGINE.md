# Development Engine

The development engine creates a job and a staged workspace outside production source.
Candidate files generate unified diffs. Explicit Creator approval is required before
integration.

Before integration, the engine snapshots affected production files in a checkpoint.
After copying an approved patch, it runs the configured post-integration command.
Failure restores each affected file or removes a newly added file, retaining the
checkpoint and execution diagnostics.

The current UI exposes job creation, candidate preparation, review, approval,
rejection, test execution, integration, and rollback status. It does not claim
hostile-code isolation.
