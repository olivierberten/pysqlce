"""Download the public sample databases used by the test-suite into tests/data/.

The files come from ErikEJ's SqlCeToolbox repository (test fixtures).
Run:  python tests/fetch_samples.py
"""

import os
import urllib.request

BASE = "https://raw.githubusercontent.com/ErikEJ/SqlCeToolbox/master/src/"
FILES = {
    "Northwind.sdf": "API/SqlCeScripting40/Tests/Northwind.sdf",
    "composite_foreign_key.sdf": "API/SqlCeScripting40/Tests/composite_foreign_key.sdf",
    "UmbracoSqlCe.sdf": "API/SqlCeScripting40/Tests/UmbracoSqlCe.sdf",
    "SqlCe35AddinStore.sdf": "GUI/SqlCe35Toolbox/Resources/SqlCe35AddinStore.sdf",
}

if __name__ == "__main__":
    target = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    os.makedirs(target, exist_ok=True)
    for name, path in FILES.items():
        dest = os.path.join(target, name)
        if os.path.exists(dest):
            print("ok      ", name)
            continue
        print("download", name)
        urllib.request.urlretrieve(BASE + path, dest)
