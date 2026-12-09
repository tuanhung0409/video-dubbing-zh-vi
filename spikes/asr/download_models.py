import os, json, hashlib, traceback
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
if __import__('sys').prefix == __import__('sys').base_prefix: raise SystemExit('Use project .venv-asr; global interpreter prohibited')
os.environ['HF_HOME']=str(ROOT/'.cache/huggingface')
os.environ['HF_HUB_DISABLE_XET']='1'
os.environ['MODELSCOPE_CACHE']=str(ROOT/'.cache/modelscope')
from huggingface_hub import HfApi, snapshot_download
out=ROOT/'reports/T002'; out.mkdir(parents=True,exist_ok=True)
lock_path=ROOT/'spikes/asr/models.lock.json'
lock=json.loads(lock_path.read_text('utf-8')) if lock_path.exists() else {'schema_version':1,'models':{}}
api=HfApi()
for key,repo in [('sensevoice','FunAudioLLM/SenseVoiceSmall'),('vad','funasr/fsmn-vad')]:
    entry=lock['models'].get(key)
    revision=entry['revision'] if entry else api.model_info(repo).sha
    dest=ROOT/'models'/key/revision
    lock['models'][key]={'repo_id':repo,'revision':revision,'relative_path':dest.relative_to(ROOT).as_posix(),'download_status':'running'}
    lock_path.write_text(json.dumps(lock,indent=2)+'\n',encoding='utf-8')
    print(key,revision,flush=True)
    snapshot_download(repo_id=repo,revision=revision,local_dir=dest,cache_dir=ROOT/'.cache/huggingface/hub',allow_patterns=['*.pt','*.mvn','*.yaml','*.json','*.model','*.txt','*.md','LICENSE*'],max_workers=2)
    files=[]
    for p in sorted(dest.rglob('*')):
        if p.is_file() and '.cache' not in p.parts:
            digest=hashlib.sha256()
            with p.open('rb') as f:
                for chunk in iter(lambda:f.read(1024*1024),b''):digest.update(chunk)
            files.append({'path':p.relative_to(dest).as_posix(),'sha256':digest.hexdigest(),'size_bytes':p.stat().st_size})
    lock['models'][key].update(download_status='complete',files=files)
    lock_path.write_text(json.dumps(lock,indent=2)+'\n',encoding='utf-8')
print('DOWNLOAD_COMPLETE',flush=True)
