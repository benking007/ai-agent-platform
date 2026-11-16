#!/usr/bin/env python3
"""Run the isolated W7 fault/load/retention lab and save a reviewable report.

No remote target option exists: this command creates localhost processes,
synthetic provider responses and a disposable SQLite database. Production
quality, distributed MySQL load and paid-model costs are NOT certified here.
"""
from __future__ import annotations
import argparse
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-dir',type=Path,required=True)
    parser.add_argument('--node-bin',type=Path,required=True)
    parser.add_argument('--output-dir',type=Path,required=True)
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[3]
    runtime=args.runtime_dir.resolve(); output=args.output_dir.resolve()
    build_path=runtime/'dist-runtime/contracts/build.json'
    if not build_path.is_file() or not (runtime/'dist-runtime/runtime-service/cli.js').is_file() or not args.node_bin.is_file():
        parser.error('Provide an explicit built runtime and Node executable.')
    output.mkdir(parents=True,exist_ok=True)
    output=output/('run_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid.uuid4().hex[:8])
    output.mkdir()
    started=time.monotonic(); version=json.loads(build_path.read_text())
    report={'schema_version':1,'started_at':datetime.now(timezone.utc).isoformat(),'provider':'synthetic','production_qualified':False,
        'runtime':version,'predeclared_local_thresholds':{'health_p95_ms':500,'max_active_roots':2,'duplicate_provider_calls':0,'unsettled_points_at_success':0},
        'excluded_gates':['paid model quality/cost','real financial source accuracy','distributed MySQL production load','production soak/cutover']}
    with tempfile.TemporaryDirectory(prefix='invstbot-w7-qualification-') as directory:
        env={**os.environ,'DB_ENGINE':'sqlite','DB_PATH':str(Path(directory)/'collection.db'),'MYFUND_DISABLE_DOTENV':'1',
            'INVSTBOT_SERVICE_ROLE':'combined','INVSTBOT_HARNESS_BACKEND':'legacy','INVSTBOT_CONTROL_SIGNING_FILE':'',
            'PYTHONPATH':os.pathsep.join([str(root/'services/myfund'),str(root/'services/invstbot')]),'AGIM_RUNTIME_DIR':str(runtime),
            'AGIM_NODE_BIN':str(args.node_bin.resolve()),'INVSTBOT_QUALIFICATION_OUTPUT':str(output)}
        # Disallow inherited routing/retention settings from an operator shell.
        for key in list(env):
            if key.startswith('INVSTBOT_AGIM_') or key.startswith('INVSTBOT_RETENTION_') or key.startswith('INVSTBOT_MICROAPP_'):
                env.pop(key)
        log=output/'qualification.log'
        with log.open('wb') as stream:
            result=subprocess.run([sys.executable,'-m','pytest','-q','--tb=short','--basetemp='+str(Path(directory)/'cases'),
                str(root/'services/invstbot/tests/test_harness_qualification_process.py')],cwd=root,env=env,stdout=stream,stderr=subprocess.STDOUT)
        report.update(exit_code=result.returncode,passed=result.returncode==0,duration_seconds=round(time.monotonic()-started,3))
        report['case_reports']=[p.name for p in sorted(output.glob('*.json')) if p.name!='qualification.json']
        (output/'qualification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'passed':report['passed'],'production_qualified':False,'report':str(output/'qualification.json')},ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__=='__main__':raise SystemExit(main())
