#!/usr/bin/env python3
"""Extract review candidates from an already downloaded official issuer filing."""
from argparse import ArgumentParser
from pathlib import Path
import json
import subprocess
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from financial_products.disclosures import extract


def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument('document',type=Path)
    p.add_argument('--stock-code',required=True)
    p.add_argument('--report-period',required=True)
    p.add_argument('--published',required=True)
    p.add_argument('--source-url',required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();raw=a.document.read_bytes()
    if len(raw)>30_000_000:p.error('Bounded issuer document exceeds 30 MB')
    if a.document.suffix.lower()=='.pdf':
        output=subprocess.run(['pdftotext','-layout',str(a.document),'-'],capture_output=True,check=True,timeout=45)
        text=output.stdout.decode('utf-8',errors='strict')
    else:text=raw.decode('utf-8',errors='strict')
    candidate=extract(text,symbol=a.stock_code,period=a.report_period,published=a.published,url=a.source_url,document_bytes=raw)
    a.output.write_text(json.dumps(candidate,ensure_ascii=False,indent=2))
    print('Saved review candidate; no database writes or automatic publication')

if __name__=='__main__':main()
