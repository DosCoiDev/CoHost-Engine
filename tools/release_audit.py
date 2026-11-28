"""Inspect release candidates without printing potential secret values.

--staged reads actual Git index blobs. Reports paths, line numbers and types only.
A clean result is not a guarantee of secrecy or a substitute for manual review.
"""
from pathlib import Path
from collections import Counter
from math import log2
import argparse,hashlib,json,os,re,subprocess,sys
ROOT=Path(__file__).resolve().parents[1]
PATTERNS={
 'private_key':r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----',
 'api_key':r'\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{24,}',
 'google_api_key':r'\bAIza[A-Za-z0-9_-]{30,}',
 'credential_url':r'https?://[^\s/:]+:[^\s/@]+@',
 'personal_windows_path':r'\b[A-Za-z]:[\\/]+Users[\\/]+[A-Za-z0-9_.-]+',
 'email_address':r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b',
}
PNG_ALLOW={'assets/host_a.png','assets/host_b.png','tests/fixtures/vision_mock_scene.png'}

def entropy(value):
    return -sum((n/len(value))*log2(n/len(value)) for n in Counter(value).values())

def candidate_files(root=ROOT):
    for directory,dirs,names in os.walk(root):
        dirs[:]=[d for d in dirs if not d.startswith(('.git','.venv','__pycache__'))
                 and d not in ('runtime','logs','events','memory','outputs','work','backups','subtitles')]
        for name in names:
            if name=='config.json' or (name.startswith('.env') and name!='.env.example') or name.endswith(('.pyc','.pyo')):continue
            p=Path(directory)/name
            yield p.relative_to(root).as_posix(),p.read_bytes()

def scan(files,denylist=()):
    findings=[];count=0;binary=[]
    env_values=[v for k,v in os.environ.items() if re.search(r'API_KEY|ACCESS_TOKEN|REFRESH_TOKEN|CLIENT_SECRET',k) and len(v)>=12]
    for name,data in files:
        count+=1
        def add(kind,line=0):
            finding=dict(file=name,type=kind,line=line)
            if line:finding['line_sha256']=hashlib.sha256(text.splitlines()[line-1].encode()).hexdigest()
            findings.append(finding)
        if name.lower().endswith('.png'):
            binary.append(name)
            if name not in PNG_ALLOW:add('unapproved_binary');continue
            from PIL import Image
            import io
            try:
                with Image.open(io.BytesIO(data)) as image:
                    if image.info or image.getexif():add('image_metadata_review_required')
            except Exception:add('invalid_image')
            continue
        try:text=data.decode('utf-8-sig')
        except UnicodeError:add('unapproved_binary');continue
        for i,line in enumerate(text.splitlines(),1):
            for kind,pattern in PATTERNS.items():
                if re.search(pattern,line):add(kind,i)
            if any(v in line for v in env_values):add('environment_secret_value',i)
            if any(term and term.casefold() in line.casefold() for term in denylist):add('private_identifier',i)
            for token in re.findall(r'(?<![A-Za-z0-9_])[A-Za-z0-9_+/=-]{32,}',line):
                # Hashes alone are not credentials; identifiers and long words
                # remain subject to manual review and independent secret scans.
                if re.fullmatch(r'[a-fA-F0-9]{32,128}',token):continue
                if entropy(token)>4.7:add('high_entropy_review',i);break
        if name=='.env.example':
            for line in text.splitlines():
                if line.strip() and not line.lstrip().startswith('#') and line.split('=',1)[-1].strip():add('nonempty_env_example')
    return dict(files_scanned=count,findings=findings,findings_count=len(findings),approved_images=binary,
                note='Paths/types only; independent scans and owner review are still required.')

def apply_reviews(report,reviews):
    known={(x['file'],x['type'],x['line_sha256']):x['reason'] for x in reviews}
    for finding in report['findings']:
        signature=(finding['file'],finding['type'],finding.get('line_sha256'))
        if finding['type']!='environment_secret_value' and signature in known:
            finding.update(reviewed_synthetic_fixture=True,review_reason=known[signature])
    report['reviewed_count']=sum(bool(f.get('reviewed_synthetic_fixture')) for f in report['findings'])
    report['blocking_count']=report['findings_count']-report['reviewed_count']
    return report

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--staged',action='store_true')
    parser.add_argument('--denylist-file',type=Path);parser.add_argument('--output',type=Path)
    parser.add_argument('--reviewed-findings',type=Path,default=ROOT/'docs/AUDIT_REVIEW.json')
    args=parser.parse_args()
    denied=json.loads(args.denylist_file.read_text('utf-8')) if args.denylist_file else []
    if args.staged:
        paths=subprocess.check_output(['git','ls-files','--cached','-z'],cwd=ROOT).decode().split('\0')
        files=((p,subprocess.check_output(['git','show',':'+p],cwd=ROOT)) for p in paths if p)
    else:files=candidate_files()
    reviews=json.loads(args.reviewed_findings.read_text('utf-8')) if args.reviewed_findings.is_file() else []
    report=apply_reviews(scan(files,denied),reviews);out=json.dumps(report,ensure_ascii=False,indent=2)
    if args.output:args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(out,'utf-8')
    print(out);raise SystemExit(1 if report['blocking_count'] else 0)
