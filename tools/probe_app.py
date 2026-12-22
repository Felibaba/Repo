"""Print Animate2's JavaScript with the huge embedded images removed: python tools/probe_app.py animate2/index.html"""
import re, sys
html = open(sys.argv[1], encoding="utf-8").read()
print(re.sub(r"data:[\w/+.-]+;base64,[A-Za-z0-9+/=]{200,}", "data:REMOVED", html))
