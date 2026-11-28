"""Runtime configuration; no private paths, keys or executable persona loaders."""
from pathlib import Path
import json,re
labels={'host_a':'Host A','host_b':'Host B','host':'Player'}
personas={}
settings={}
project_root=None
def read_config(root,path=None):
    p=Path(path) if path else root/'config.json'
    if not p.is_file() and path is None:p=root/'config.example.json'
    return json.loads(p.read_text('utf-8'))
def data_root(root):
    # Patched test roots must not inherit the production data directory.
    if project_root!=root:return root
    value=Path(settings.get('data_dir','.'))
    return value if value.is_absolute() else root/value
def configure(config,root):
    global settings,project_root
    settings=config;project_root=root
    def check(value):
        if isinstance(value,dict):
            for key,item in value.items():
                if key.lower() in ('api_key','apikey','password','access_token','refresh_token','client_secret','cookie','authorization'):
                    raise ValueError('Credentials must be environment variables, not config fields: '+key)
                check(item)
        elif isinstance(value,list):
            for item in value:check(item)
    check(config)
    identities=config.get('characters',{})
    labels.clear();labels.update({'host_a':'Host A','host_b':'Host B','host':'Player'})
    labels['host']=config.get('player_name','Player')
    personas.clear()
    for key in ('host_a','host_b'):
        item=identities.get(key,{})
        labels[key]=item.get('name',labels[key])
        if item.get('persona'):
            path=Path(item['persona']);path=path if path.is_absolute() else root/path
            personas[key]=path.read_text('utf-8')
    import subtitles,director
    subtitles.LABELS.update(labels)
    director.runtime_identity='\nConfigured participants: '+json.dumps(labels,ensure_ascii=False)+'. Language: '+config.get('language','ja')+'. All spoken replies must use this configured language, regardless of Japanese headings.'
