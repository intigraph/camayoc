"""Offline device executable: reveal argv and env names, never env values."""
import json
import os
import sys
print(json.dumps({'argv':sys.argv[1:], 'env_names': sorted(os.environ)}))
