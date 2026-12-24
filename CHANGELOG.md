# Changelog

Notable changes to pw-foundation, newest first. 1.x releases are additive (see CONTRIBUTING) except
the entries marked **Not additive**.

## v1.3.0 — 2026-12-23

- **Not additive:** after `setup_logging(app_logger_name="x")`, at least the warnings and errors that
  pw-foundation and pw-core log (`pw_foundation.*`, such as `env_var_malformed`, and `pw_core.*`) go
  to the same console and file handlers as `x`, subject to the console's level. A handler on the root
  logger still receives them.
- **Not additive:** `AppConfig` logs an `env_var_malformed` warning when an environment value for an
  int or float setting cannot be read, an empty one included. The setting still gets its default.
- **Not additive:** a `KeyboardInterrupt` stops `run_parallel` at more than one worker, and any batch
  its running items start: items not yet started are dropped in each, and the exception is raised
  after a wait for the ones running.
- `pw-doctor`: the `env.resolution` row lists `LOG_TRACEBACK_LOCALS`.

## v1.2.0 — 2026-12-21

- `pw_foundation.log.is_configured()`: whether `setup_logging()` has been called, directly or by
  the implicit setup.
- `pw-doctor --release`: `release.versions` WARNs, where it PASSed, when the versions match but the
  CHANGELOG's first version heading, or a `##` heading above it, says unreleased. The exit code is
  unchanged.

## v1.1.0 — 2026-12-19

- **Not additive:** console tracebacks leave out each frame's local variables.
  `setup_logging(traceback_locals=True)` or `LOG_TRACEBACK_LOCALS=1` shows them, secrets included.
  The JSON-lines log file is unchanged.
- **Not additive:** `pw-guards` checks pw-core's plugin before it reads `.pw-guards.toml`, and exits
  2 naming the plugin when its `RULES` or `DB_MODULES` is not a tuple or list of rules or of module
  names, or when it reuses a rule name.
- `pw-guards`: an unknown rule on a project without pw-core says that pw-core's rules need pw-core
  installed.
- `pw-doctor`: the `leftovers` row names the starter rules `pw-setup` copied that no installed
  package ships any more. Check names and details are not read as markup, so a `[/]` in one no
  longer stops the report.
- `pw-setup` pins a 0.x release to its patch (`~=0.27.3`).
- The `framework-first` starter rule names pw-core's `AppConfig` on a pw-core project.

## v1.0.0 — 2026-10-18

Initial release: the foundation layer of pf-core 0.26.0 as its own package, `pw_foundation`.

- `pw_foundation.log`, `pw_foundation.exceptions`, `pw_foundation.config`, `pw_foundation.output`, `pw_foundation.parallel`,
  `pw_foundation.services.Service`.
- `pw_foundation.utils`: `io`, `env`, `hashing`, `slugify`, `dates`, `ids` (`generate_id`; table-checked
  allocation lives in pw-core's `pw_core.db.ids`), `json`, `yaml`, `throttle`, `config_path`,
  `periods`, `reload_cache`. The LLM-output helpers (`json_recovery`, `vocab`, `similarity`,
  `relative_dates`) stay in pw-core.
- `AppConfig` carries the generic settings (`LOG_LEVEL`, `LOG_FILE`, `APP_NAME`, `APP_URL`);
  the framework settings live on pw-core's subclass.
- The structural build gate: `pw-guards` / `python -m pw_foundation.guards`, configured by
  `.pw-guards.toml` (`[tool.pw_guards]`). The framework check's rules cover pw-foundation's own
  facilities; pw-core contributes rules for its own (`pw_core.guards_rules.RULES`) and the db
  modules the layering checker watches (`DB_MODULES`) when installed. A rule added in 1.x is off
  until a project lists it under `enable`. A present `.pw-guards.toml` without a
  `[tool.pw_guards]` table exits 2. A leftover `.pf-guards.toml` or `[tool.pf_guards]`
  table exits 2 with the rename message.
- `pw-doctor`: loaded copy and version of pw-foundation and, when installed, pw-core, with a
  `copy.mixed` warning when one is editable and the other from site-packages; interpreter; env
  resolution; consumer wiring; `--release` checks (the CHANGELOG row reads `## vX.Y.Z`, `## [X.Y.Z]`
  and `## X.Y.Z` headings). pw-core supplies its own checks through
  `pw_core.doctor.checks()`.
- `pw-setup`: links `docs/pw-foundation` (and `docs/pw-core` when installed) to the bundled docs,
  copies the seven starter rules shipped in `pw_foundation/rules/` into `.ai/rules/` (an edited rule is
  kept; an unedited copy follows the shipped one), points `.claude/` and `.cursor/` at `.ai/`,
  adds the docs links to `.gitignore`, writes a first `.pw-guards.toml` or migrates a legacy
  `.pf-guards.toml` into it, and removes leftover links. It refuses a directory that is not a
  project. `pw-doctor` reports `wiring.rules`, `wiring.editor_links`, `wiring.guards_config` and
  `wiring.leftovers`; a docs link into a different copy of the package is a FAIL.
