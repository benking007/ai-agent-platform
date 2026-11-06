"""Restartable, leased per-scope jobs with bounded processes and real watermarks.

The operator supplies checked-in manifests and service roots, never API callers.
Only JSON command vectors are accepted; no shell evaluation or remote code.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import sqlite3
import string
import subprocess
import tempfile
import threading
import time
import uuid
from zoneinfo import ZoneInfo

MAX_OUTPUT = 256_000
STDERR_TAIL = 65_536
MAX_STDERR_FILES = 200
NAME = re.compile(r"^[a-zA-Z0-9_.-]{1,100}$")
DDL = """
CREATE TABLE IF NOT EXISTS job_config(job TEXT PRIMARY KEY, spec_hash TEXT NOT NULL, universe_hash TEXT NOT NULL,
  synced_at REAL NOT NULL, expected_scopes INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS scope_work(job TEXT NOT NULL, scope TEXT NOT NULL, context TEXT NOT NULL,
  active INTEGER NOT NULL, next_at REAL NOT NULL, lease TEXT, lease_until REAL, attempts INTEGER NOT NULL DEFAULT 0,
  last_success REAL, valid_until REAL, coverage_start TEXT, coverage_end TEXT, row_count INTEGER,
  source TEXT, method_version TEXT, error TEXT, PRIMARY KEY(job,scope));
CREATE INDEX IF NOT EXISTS ix_scope_due ON scope_work(active,next_at,lease_until);
CREATE TABLE IF NOT EXISTS audit(id TEXT PRIMARY KEY, job TEXT NOT NULL,scope TEXT NOT NULL,
  started_at REAL NOT NULL,completed_at REAL NOT NULL,status TEXT NOT NULL,error TEXT);
"""


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def read_manifest(filename):
    path = Path(filename)
    if path.stat().st_size > 1_000_000:
        raise ValueError("manifest too large")
    body = json.loads(path.read_bytes())
    service = body["service"]
    if not NAME.fullmatch(service) or not isinstance(body.get("jobs"), list):
        raise ValueError("invalid manifest")
    jobs = []
    for spec in body["jobs"]:
        if not NAME.fullmatch(spec["id"]) or spec.get("service", service) != service:
            raise ValueError("invalid job identity")
        if not 1 <= spec["interval_seconds"] <= 31_536_000 or not 1 <= spec["ttl_seconds"] <= 31_536_000:
            raise ValueError("invalid collection cadence")
        if spec["interval_seconds"] >= spec["ttl_seconds"]:
            raise ValueError("refresh interval must precede expiry")
        if not isinstance(spec.get("products"), list) or any(type(n) is not int or not 1 <= n <= 300 for n in spec["products"]):
            raise ValueError("invalid product list")
        if not isinstance(spec.get("command"), list) or not 2 <= len(spec["command"]) <= 50:
            raise ValueError("fixed command vector required")
        for arg in spec["command"]:
            if not isinstance(arg, str) or not arg or len(arg) > 2048 or "\x00" in arg:
                raise ValueError("invalid command argument")
        if spec.get("universe", "global") != "global" and not spec.get("universe_command"):
            raise ValueError("non-global collection requires an executable universe_command")
        mode = spec.get("coverage_mode", "partition" if spec.get("universe") == "catalog_days" else "shared")
        if mode not in {"shared", "partition"}:
            raise ValueError("invalid coverage mode")
        jobs.append({**spec, "coverage_mode": mode, "service": service, "timeout_seconds": spec.get("timeout_seconds", 180),
                     "require_source_expiry": spec.get("require_source_expiry", True),
                     "depends_on": spec.get("depends_on", spec.get("dependencies", []))})
    if len({job["id"] for job in jobs}) != len(jobs):
        raise ValueError("duplicate job identity")
    return jobs


def environment(root):
    """Literal dotenv, with no shell expansions; manifests never contain secrets."""
    values = dict(os.environ)
    path = root / ".env"
    if path.exists():
        if path.stat().st_size > 128_000:
            raise ValueError("environment file too large")
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if sep and re.fullmatch(r"[A-Z_][A-Z0-9_]*", key):
                value = value.strip()
                if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
                    value = value[1:-1]
                values.setdefault(key, value)
    # A service root is only one of the import roots: systemd may inject sibling
    # roots (ifund keeps its package under backend/). Prepending keeps the
    # service root first while preserving everything the unit declared.
    existing_path = values.get("PYTHONPATH", "")
    values["PYTHONPATH"] = str(root) + (os.pathsep + existing_path if existing_path else "")
    values["PYTHONUNBUFFERED"] = "1"
    return values


def command(vector, context, root, env):
    result = []
    for item in vector:
        fields = [field for _, field, fmt, conversion in string.Formatter().parse(item) if field is not None]
        if any(not re.fullmatch(r"[a-z_]+", field) or field not in context for field in fields):
            raise ValueError("unknown command placeholder")
        result.append(item.format_map(context))
    if result[0] in {"python", "python3"}:
        options = [root / ".venv/bin/python", root / "venv/bin/python"]
        executable = env.get("OPEN_COLLECTION_PYTHON") or next((str(p) for p in options if p.is_file()), None)
        if not executable:
            raise ValueError("configure OPEN_COLLECTION_PYTHON or a service virtualenv")
        result[0] = executable
    if not Path(result[0]).is_absolute():
        raise ValueError("collection executable must be absolute")
    return result


_STDERR_CONTEXT = threading.local()


def set_stderr_context(directory, label):
    """Ambient (stderr dir, label) for the current worker thread."""
    _STDERR_CONTEXT.directory = str(directory) if directory else None
    _STDERR_CONTEXT.label = str(label or "job")


def clear_stderr_context():
    _STDERR_CONTEXT.directory = None
    _STDERR_CONTEXT.label = None


def _safe_stem(label):
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(label or "job")).strip("._-") or "job"
    return stem[:60]


def _prune_stderr(directory, keep=MAX_STDERR_FILES):
    try:
        entries = sorted(directory.glob("*.log"), key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError:
        return
    for stale in entries[keep:]:
        try:
            stale.unlink()
        except OSError:
            return


def preserve_stderr(errors, directory=None, label=None, tail=STDERR_TAIL, suffix=""):
    """Keep the tail of a failed child's stderr on disk and return a short fingerprint.

    The body never reaches sqlite: scope_work/audit stay free of provider payloads
    and credentials, while the operator still gets a file to open. Identical bodies
    collapse to the same fingerprint, so a repeated failure points at one file.
    """
    directory = directory or getattr(_STDERR_CONTEXT, "directory", None)
    label = label or getattr(_STDERR_CONTEXT, "label", None)
    if not directory:
        return ""
    errors.seek(0, os.SEEK_END)
    if errors.tell() <= 0:
        return ""
    errors.seek(max(0, errors.tell() - tail))
    body = errors.read()
    fingerprint = hashlib.sha256(body).hexdigest()[:8]
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target, 0o700)
    except OSError:
        pass
    name = target / f"{_safe_stem(f'{label}{suffix}')}-{int(time.time())}-{os.getpid()}-{fingerprint}.log"
    try:
        descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        descriptor = None
    if descriptor is not None:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(body)
        _prune_stderr(target)
    return fingerprint


def _fail(code, errors, fallback=None):
    fingerprint = preserve_stderr(errors)
    if not fingerprint and fallback is not None:
        # Some collectors report failures only as a JSON payload on stdout and
        # write nothing to stderr (scripts/open_base_runtime.py is one). Keep the
        # stdout tail too, otherwise the error code has no file to point at.
        fingerprint = preserve_stderr(fallback, suffix="-stdout")
    raise RuntimeError(code + (("_s" + fingerprint) if fingerprint else ""))


def run_json(argv, root, env, timeout, stopped, max_output=MAX_OUTPUT):
    """Bound output on disk, kill the whole process group on timeout or shutdown."""
    if not 1 <= timeout <= 3600:
        raise ValueError("bounded timeout required")
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                   stdout=output, stderr=errors, start_new_session=True)
        deadline = time.monotonic() + timeout
        error = None
        while process.poll() is None:
            if stopped.wait(0.05):
                error = "shutdown"
            elif time.monotonic() >= deadline:
                error = "timeout"
            elif output.tell() + errors.tell() > max_output:
                error = "output_budget"
            if error:
                try:
                    if process.poll() is None:
                        try:
                            os.killpg(process.pid, signal.SIGTERM)
                        except PermissionError:
                            # macOS can return EPERM for the just-exited group;
                            # reap it before distinguishing that race from denial.
                            if process.poll() is None:
                                raise
                    process.wait(timeout=2)
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
                _fail(error, errors, output)
        if process.returncode:
            _fail("collector_exit_" + str(process.returncode), errors, output)
        if output.tell() > max_output:
            _fail("output_budget", errors)
        output.seek(0)
        lines = output.read(max_output + 1).decode("utf-8", errors="strict").splitlines()
        if not lines:
            raise ValueError("collector_missing_quality_report")
        result = json.loads(lines[-1])
        if not isinstance(result, dict):
            raise ValueError("collector_invalid_quality_report")
        return result


def context_for(job, now):
    end = datetime.fromtimestamp(now, ZoneInfo("Asia/Shanghai")).date()
    lookback = job.get("lookback_days", 366 if job.get("start_policy") == "quarter_history" else
                       1830 if job.get("start_policy") == "nav_5y" else 30)
    if type(lookback) is not int or not 0 <= lookback <= 3660:
        raise ValueError("invalid lookback")
    start = end - timedelta(days=lookback)
    return {"start": start.isoformat(), "end": end.isoformat(), "today": end.isoformat(), "previous_day": (end-timedelta(days=1)).isoformat(),
            "start_month": start.strftime("%Y%m"), "end_month": end.strftime("%Y%m"),
            "quarter": f"{end.year}Q{(end.month - 1) // 3 + 1}"}


class Controller:
    def __init__(self, database, jobs, roots, *, clock=time.time, runner=run_json, workers=4, stderr_dir=None):
        self.database, self.jobs, self.roots = str(database), {j["id"]: j for j in jobs}, roots
        self.stderr_dir = Path(stderr_dir) if stderr_dir else Path(database).parent / "stderr"
        self.clock, self.runner, self.workers = clock, runner, workers
        self.stopped = threading.Event()
        Path(database).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(DDL)
            columns = {row[1] for row in conn.execute('PRAGMA table_info(scope_work)')}
            if 'result_state' not in columns:
                conn.execute("ALTER TABLE scope_work ADD COLUMN result_state TEXT NOT NULL DEFAULT 'pending'")
            columns = {row[1] for row in conn.execute('PRAGMA table_info(job_config)')}
            if 'universe_metadata' not in columns:
                conn.execute("ALTER TABLE job_config ADD COLUMN universe_metadata TEXT NOT NULL DEFAULT '{}'")
            if 'last_claimed' not in columns:
                conn.execute('ALTER TABLE job_config ADD COLUMN last_claimed INTEGER NOT NULL DEFAULT 0')
        for job in jobs:
            if job["service"] not in roots or not 1 <= workers <= 8:
                raise ValueError("service root or worker bound missing")
            if any(dependency not in self.jobs for dependency in job["depends_on"]):
                raise ValueError("unknown dependency")
        visiting, visited = set(), set()
        def visit(name):
            if name in visiting:
                raise ValueError("cyclic job dependency")
            if name in visited:
                return
            visiting.add(name)
            for dependency in self.jobs[name]["depends_on"]:
                visit(dependency)
            visiting.remove(name)
            visited.add(name)
        for name in self.jobs:
            visit(name)

    def connect(self):
        conn = sqlite3.connect(self.database, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def sync(self, job):
        now, root = self.clock(), self.roots[job["service"]]
        ctx = context_for(job, now)
        env = environment(root)
        missing = [name for name in job.get("env_required", []) if not env.get(name)]
        if missing:
            raise ValueError("missing_collector_configuration")
        if job.get("universe", "global") == "global":
            scopes = [{"scope_id": "*"}]
            metadata = {'universe': 'global'}
        else:
            try:
                set_stderr_context(self.stderr_dir, f"universe-{job['id']}")
                raw = self.runner(command(job["universe_command"], ctx, root, env), root, env, 60, self.stopped, 16_000_000)
            finally:
                clear_stderr_context()
            scopes = raw.get("members")
            if raw.get("complete") is not True or not isinstance(scopes, list) or not 1 <= len(scopes) <= min(job.get("max_members", 100000), 100000):
                raise ValueError("universe_not_complete")
            metadata = {k: v for k, v in raw.items() if k != 'members' and isinstance(v, (int, str, bool, float))}
        prepared = []
        for scope in scopes:
            def valid_value(key, value):
                if not isinstance(key, str) or not isinstance(value, str):
                    return False
                if key == 'stock_codes':
                    return len(value) <= 349 and re.fullmatch(r'\d{6}(?:,\d{6}){0,49}', value) is not None
                if key == 'symbols':
                    return len(value) <= 699 and re.fullmatch(r'[0-9A-Za-z]{2,9}\.(?:SH|SZ|BJ|SI)(?:,[0-9A-Za-z]{2,9}\.(?:SH|SZ|BJ|SI)){0,49}', value) is not None
                return len(value) <= 128
            if not isinstance(scope, dict) or any(not valid_value(k, v) for k, v in scope.items()):
                raise ValueError("invalid_universe_member")
            identity = scope.get("scope_id") or scope.get("fund_code") or scope.get("stock_code") or scope.get("symbol")
            if not identity or len(identity) > 128:
                raise ValueError("missing_scope_identity")
            prepared.append((identity, canonical(scope)))
        if len({identity for identity, _ in prepared}) != len(prepared):
            raise ValueError("duplicate_universe_identity")
        spec_hash = hashlib.sha256(canonical(job).encode()).hexdigest()
        universe_hash = hashlib.sha256(canonical(sorted(identity for identity, _ in prepared)).encode()).hexdigest()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute("SELECT * FROM job_config WHERE job=?", (job["id"],)).fetchone()
            changed = old is not None and old["spec_hash"] != spec_hash
            conn.execute("UPDATE scope_work SET active=0 WHERE job=?", (job["id"],))
            for identity, context in prepared:
                previous = conn.execute('SELECT context FROM scope_work WHERE job=? AND scope=?', (job['id'], identity)).fetchone()
                old_role = {k: v for k, v in json.loads(previous['context']).items() if k not in ctx} if previous else None
                new_role = {k: v for k, v in json.loads(context).items() if k not in ctx}
                conn.execute("INSERT INTO scope_work(job,scope,context,active,next_at) VALUES(?,?,?,1,?) "
                             "ON CONFLICT(job,scope) DO UPDATE SET active=1,context=excluded.context",
                             (job["id"], identity, context, now))
                if previous and old_role != new_role:
                    conn.execute("UPDATE scope_work SET next_at=?,valid_until=0,lease=NULL,lease_until=NULL,result_state='pending' WHERE job=? AND scope=?",
                                 (now, job['id'], identity))
            if changed:
                conn.execute("UPDATE scope_work SET next_at=?,valid_until=0,lease=NULL,lease_until=NULL WHERE job=?", (now, job["id"]))
            conn.execute("INSERT INTO job_config(job,spec_hash,universe_hash,synced_at,expected_scopes,universe_metadata) VALUES(?,?,?,?,?,?) ON CONFLICT(job) DO UPDATE SET "
                         "spec_hash=excluded.spec_hash,universe_hash=excluded.universe_hash,synced_at=excluded.synced_at,expected_scopes=excluded.expected_scopes,universe_metadata=excluded.universe_metadata",
                         (job["id"], spec_hash, universe_hash, now, len(prepared), canonical(metadata)))

    def claim(self, lane=None):
        now = self.clock()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            eligible = []
            for job in self.jobs.values():
                realtime = self.realtime(job)
                if lane is not None and (lane == 'realtime') != realtime:
                    continue
                parallel = job.get('max_parallel', 1)
                if type(parallel) is not int or not 1 <= parallel <= 8:
                    raise ValueError('invalid_job_parallel_limit')
                active = conn.execute('SELECT COUNT(*) FROM scope_work WHERE job=? AND active=1 AND lease_until>?', (job['id'], now)).fetchone()[0]
                if active >= parallel:
                    continue
                blocked = False
                scope_conditions, scope_params = [], []
                valid_dependency = "(d.error IS NULL)"
                if job.get('accept_verified_absence') is True:
                    valid_dependency = "(d.error IS NULL OR d.result_state IN ('not_disclosed','not_applicable'))"
                for dependency in job["depends_on"]:
                    if job.get('universe', 'global') != 'global' and self.jobs[dependency].get('universe', 'global') != 'global' and job.get('dependency_mode', 'scope') != 'all':
                        scope_conditions.append('EXISTS(SELECT 1 FROM scope_work d WHERE d.job=? AND d.scope=w.scope AND d.active=1 AND d.valid_until>? AND '+valid_dependency+')')
                        scope_params.extend((dependency, now))
                        continue
                    state = conn.execute("SELECT COUNT(*) AS n,SUM(CASE WHEN d.valid_until>? AND "+valid_dependency+" THEN 1 ELSE 0 END) AS fresh "
                                         "FROM scope_work d WHERE job=? AND active=1", (now, dependency)).fetchone()
                    dependency_config = conn.execute("SELECT expected_scopes,synced_at FROM job_config WHERE job=?", (dependency,)).fetchone()
                    if (dependency_config is None or now - dependency_config['synced_at'] > 86400
                            or not state["n"] or state["n"] != dependency_config['expected_scopes'] or state["n"] != state["fresh"]):
                        blocked = True
                        break
                if blocked:
                    continue
                clauses = (' AND ' + ' AND '.join(scope_conditions)) if scope_conditions else ''
                candidate = conn.execute("SELECT w.* FROM scope_work w WHERE w.job=? AND w.active=1 AND w.next_at<=? "
                    "AND (w.lease_until IS NULL OR w.lease_until<=?)" + clauses + " ORDER BY w.next_at,w.scope LIMIT 1",
                    (job["id"], now, now, *scope_params)).fetchone()
                if candidate:
                    fair = conn.execute('SELECT last_claimed FROM job_config WHERE job=?',(job['id'],)).fetchone()
                    eligible.append((fair[0] if fair else 0,candidate))
            if eligible:
                _,row = min(eligible, key=lambda item: (item[0],item[1]['next_at'],item[1]['job'],item[1]['scope']))
                job = self.jobs[row["job"]]
                lease = uuid.uuid4().hex
                conn.execute("UPDATE scope_work SET lease=?,lease_until=? WHERE job=? AND scope=?",
                             (lease, now + job.get("timeout_seconds", 180) + 30, row["job"], row["scope"]))
                conn.execute('UPDATE job_config SET last_claimed=(SELECT maximum FROM (SELECT COALESCE(MAX(last_claimed),0)+1 AS maximum FROM job_config)) WHERE job=?',(row['job'],))
                return {**dict(row), "lease": lease}
        return None

    @staticmethod
    def realtime(job):
        return job.get('lane') == 'realtime' or job['interval_seconds'] <= 300

    def execute(self, item):
        job, now = self.jobs[item["job"]], self.clock()
        root = self.roots[job["service"]]
        error, quality, result_state = None, None, 'failed'
        set_stderr_context(self.stderr_dir, f"{item['job']}-{item['scope']}")
        try:
            env = environment(root)
            ctx = {**context_for(job, now), **json.loads(item["context"])}
            result = self.runner(command(job["command"], ctx, root, env), root, env,
                                 job.get("timeout_seconds", 180), self.stopped)
            quality = result.get("quality", result)
            if quality.get('status') in {'not_disclosed', 'not_applicable'} and quality.get('complete') is True and quality.get('evidence'):
                observed, expiry = quality.get('observed_at'), quality.get('valid_until')
                if job.get('require_source_expiry') or observed is not None or expiry is not None:
                    if any(type(value) not in (int, float) or not math.isfinite(value) for value in (observed, expiry)):
                        raise ValueError('collector_missing_absence_expiry')
                    if observed > self.clock() + 5 or min(expiry, observed + job['ttl_seconds']) <= self.clock() or expiry <= observed:
                        raise ValueError('collector_absence_expired_or_clock_invalid')
                result_state = quality['status']
                raise RuntimeError('source_' + result_state)
            partial = quality.get('status') == 'partial' and quality.get('complete') is False
            if not partial and (quality.get("status") != "ready" or quality.get("complete") is not True):
                raise ValueError("collector_quality_not_ready")
            count = quality.get("row_count")
            if type(count) is not int or count < 0 or (partial and count == 0) or (count == 0 and quality.get("verified_empty") is not True):
                raise ValueError("collector_missing_row_evidence")
            for field in ("coverage_start", "coverage_end"):
                date.fromisoformat(quality[field])
            if quality["coverage_start"] > quality["coverage_end"]:
                raise ValueError("reversed_quality_window")
            if not quality.get("source") or not quality.get("method_version"):
                raise ValueError("collector_missing_provenance")
            observed, expiry = quality.get('observed_at'), quality.get('valid_until')
            if job.get('require_source_expiry') or observed is not None or expiry is not None:
                if any(type(value) not in (int, float) or not math.isfinite(value) for value in (observed, expiry)):
                    raise ValueError('collector_missing_source_expiry')
                if observed > self.clock() + 5 or min(expiry, observed + job['ttl_seconds']) <= self.clock() or expiry <= observed:
                    raise ValueError('collector_source_expired_or_clock_invalid')
            result_state = 'partial' if partial else 'ready'
        except Exception as exc:
            # No provider payload, credentials, command args or stderr are logged.
            # Run-time stderr bodies land in <database>/stderr/ and are referenced
            # only by the _s<fingerprint> suffix of the error code.
            error = str(exc) if isinstance(exc, (ValueError, RuntimeError)) and NAME.fullmatch(str(exc)) else type(exc).__name__
        finally:
            clear_stderr_context()
        completed = self.clock()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute("SELECT lease,attempts FROM scope_work WHERE job=? AND scope=?",
                                   (item["job"], item["scope"])).fetchone()
            if not current or current["lease"] != item["lease"]:
                return
            if error:
                attempts = current["attempts"] + 1
                retry = job['interval_seconds'] if result_state in {'not_disclosed', 'not_applicable'} else min(job["interval_seconds"], 3600, 5 * 2 ** min(attempts, 9))
                absence_expiry = min(quality.get('valid_until', completed + job['ttl_seconds']), quality.get('observed_at', completed) + job['ttl_seconds']) if result_state in {'not_disclosed', 'not_applicable'} else 0
                conn.execute("UPDATE scope_work SET lease=NULL,lease_until=NULL,next_at=?,attempts=?,error=?,result_state=?,valid_until=? WHERE job=? AND scope=?",
                             (min(completed + retry, max(completed + 1, absence_expiry - min(60, job["ttl_seconds"] / 3))) if absence_expiry else completed + retry, attempts, error, result_state, absence_expiry, item["job"], item["scope"]))
            else:
                source_expiry = quality.get('valid_until', completed + job['ttl_seconds'])
                effective_expiry = min(source_expiry, quality.get('observed_at', completed) + job['ttl_seconds'])
                conn.execute("UPDATE scope_work SET lease=NULL,lease_until=NULL,next_at=?,attempts=0,error=?,result_state=?,last_success=?,valid_until=?,"
                             "coverage_start=?,coverage_end=?,row_count=?,source=?,method_version=? WHERE job=? AND scope=?",
                             (completed + job["interval_seconds"] if result_state == "partial" else min(completed + job["interval_seconds"], max(completed + 1, effective_expiry - min(60, job["ttl_seconds"] / 3))),
                              'source_partial' if result_state == 'partial' else None, result_state,
                              quality.get('observed_at', completed), effective_expiry, quality["coverage_start"],
                              quality["coverage_end"], quality["row_count"], quality["source"], quality["method_version"], item["job"], item["scope"]))
            conn.execute("INSERT INTO audit VALUES(?,?,?,?,?,?,?)", (uuid.uuid4().hex, item["job"], item["scope"], now, completed,
                                                                     "failed" if error else result_state if result_state == "partial" else "succeeded", error))

    def tick(self):
        items = []
        for _ in range(self.workers):
            item = self.claim()
            if item:
                items.append(item)
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            list(pool.map(self.execute, items))
        return len(items)

    def snapshot(self):
        now, products, jobs = self.clock(), {}, {}
        with self.connect() as conn:
            for name, job in self.jobs.items():
                config = conn.execute("SELECT * FROM job_config WHERE job=?", (name,)).fetchone()
                counts = conn.execute("SELECT COUNT(*) AS n,SUM(CASE WHEN valid_until>? AND error IS NULL THEN 1 ELSE 0 END) AS fresh "
                    "FROM scope_work WHERE job=? AND active=1", (now, name)).fetchone()
                total, count = counts['n'], counts['fresh'] or 0
                expected = config['expected_scopes'] if config else 0
                universe_intact = config is not None and total == expected and expected > 0 and now - config['synced_at'] <= 86400
                complete = universe_intact and count == expected
                states = {state: 0 for state in ('pending', 'ready', 'partial', 'failed', 'not_disclosed', 'not_applicable')}
                for row in conn.execute('SELECT result_state,COUNT(*) AS n FROM scope_work WHERE job=? AND active=1 GROUP BY result_state', (name,)):
                    if row['result_state'] in states:
                        states[row['result_state']] = row['n']
                item = {'status': 'ready' if complete else 'not_ready', 'scope_count': count,
                        'expected_scope_count': expected, 'row_count': 0, 'scope_states': states,
                        'universe': json.loads(config['universe_metadata']) if config else {}}
                for state in ('not_disclosed', 'not_applicable'):
                    if universe_intact and states[state] == expected:
                        absence_expiry=conn.execute('SELECT MIN(valid_until) FROM scope_work WHERE job=? AND active=1',(name,)).fetchone()[0]
                        if absence_expiry and absence_expiry > now:
                            item['status'] = state
                            item['valid_until'] = absence_expiry
                partial_count = conn.execute("SELECT COUNT(*) FROM scope_work WHERE job=? AND active=1 AND result_state='partial' AND valid_until>?", (name, now)).fetchone()[0]
                if partial_count and universe_intact:
                    item['status'] = 'partial'
                if count or partial_count:
                    bounds = conn.execute("SELECT MIN(last_success) AS observed,MIN(valid_until) AS expiry,MAX(coverage_start) AS first,"
                        "MIN(coverage_end) AS last,SUM(row_count) AS n FROM scope_work WHERE job=? AND active=1 AND valid_until>? AND (error IS NULL OR result_state='partial')",
                        (name, now)).fetchone()
                    provenance = conn.execute("SELECT DISTINCT source,method_version FROM scope_work WHERE job=? AND active=1 "
                        "AND valid_until>? AND (error IS NULL OR result_state='partial') LIMIT 100", (name, now)).fetchall()
                    item.update(last_success=bounds['observed'], valid_until=bounds['expiry'],
                        coverage_start=bounds['first'], coverage_end=bounds['last'], row_count=bounds['n'] or 0,
                        source=sorted({row['source'] for row in provenance}), method_version=sorted({row['method_version'] for row in provenance}))
                    if job.get('coverage_mode', 'partition' if job.get('universe') == 'catalog_days' else 'shared') == 'partition':
                        intervals = conn.execute("SELECT coverage_start,coverage_end FROM scope_work WHERE job=? AND active=1 "
                            "AND valid_until>? AND error IS NULL ORDER BY coverage_start,coverage_end", (name, now))
                        first, last, contiguous = None, None, True
                        for interval in intervals:
                            start, end = date.fromisoformat(interval[0]), date.fromisoformat(interval[1])
                            if start > end or (last is not None and start > last + timedelta(days=1)):
                                contiguous = False
                            first = start if first is None else min(first, start)
                            last = end if last is None else max(last, end)
                        if first is not None:
                            item.update(coverage_start=first.isoformat(), coverage_end=last.isoformat())
                        if not contiguous:
                            item['status'] = 'not_ready'
                    if item['coverage_start'] > item['coverage_end']:
                        item['status'] = 'not_ready'
                jobs[name] = item
                for number in job["products"]:
                    key = f"api-{number:03d}"
                    existing = products.get(key)
                    combined = dict(item)
                    if existing and existing != item:
                        # Do not mutate the job or contaminate its other products.
                        statuses = {existing['status'], item['status']}
                        status = 'partial' if statuses <= {'ready', 'partial'} and 'partial' in statuses else 'ready' if statuses == {'ready'} else 'not_ready'
                        combined.update(status=status,
                                        valid_until=min(existing.get("valid_until", 0), item.get("valid_until", 0)))
                    products[key] = combined
        return {"generated_at": now, "status": "ready" if jobs and all(x["status"] == "ready" for x in jobs.values()) else "not_ready",
                "products": products, "jobs": jobs}

    def export(self, filename):
        target = Path(filename)
        target.parent.mkdir(parents=True, exist_ok=True)
        output = canonical(self.snapshot()) + "\n"
        temporary = target.with_suffix(".tmp." + uuid.uuid4().hex)
        with temporary.open("w") as stream:
            stream.write(output)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)

    def prune(self, days=30):
        if not 7 <= days <= 365:
            raise ValueError("bounded retention required")
        with self.connect() as conn:
            conn.execute("DELETE FROM audit WHERE completed_at<?", (self.clock() - days * 86400,))
