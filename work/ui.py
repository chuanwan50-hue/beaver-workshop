"""Rebuild both embedded views from the checked-in script and the bundled artwork."""
from pathlib import Path
import subprocess,re
src=Path('src');assets,paper=(src/'ui/selection-assets.txt').read_text().split('\n',1)
for name in ['panel','bot-quick']:
    path=src/'源码'/(name+'.html');html=path.read_text()
    start=html.index('const quick=')
    end=html.index('</script>',start)
    js=(src/'ui/selection.js').read_text()
    body=js[js.index('const quick='):].replace('const quick=__QUICK__, initial=__ART__, skin=__SKIN__, symbols=__SYMBOLS__;','const quick='+str(name=='bot-quick').lower()+', initial='+assets).replace('__PAPER__',paper)
    html=html[:start]+body+html[end:]
    for part in re.findall('<script>(.*?)</script>',html,flags=re.S):
        subprocess.run(['node','--check'],input=part,text=True,check=True)
    path.write_text(html)
