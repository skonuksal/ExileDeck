import json
import os
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

meta=json.loads(Path('package.json').read_text())
plugin=json.loads(Path('plugin.json').read_text())
version=meta['version']
assert plugin['name']=='ExileDeck' and meta['repository']=='https://github.com/skonuksal/ExileDeck'
expected_tag="v"+version
assert os.getenv("RELEASE_TAG",expected_tag)==expected_tag
files=['plugin.json','package.json','README.md','main.py','LICENSE','dist/index.js',
       'py_modules/dqpanel.py','py_modules/empty_sockets.py','dist/assets/core.js','dist/assets/eng.bin']
files.extend(str(p) for p in sorted(Path('licenses').glob('*.txt')))
with ZipFile('ExileDeck-'+version+'.zip','w',compression=ZIP_DEFLATED) as z:
    for f in files:
        info=__import__('zipfile').ZipInfo('ExileDeck/'+f)
        info.external_attr=0o100644<<16
        z.writestr(info,Path(f).read_bytes(),compress_type=ZIP_DEFLATED)
