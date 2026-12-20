# Validation locale

Depuis une copie de développement sans base de production, Python 3.12 sous Linux.

```sh
python -m venv /tmp/kapowarr-test
. /tmp/kapowarr-test/bin/activate
python -m pip install -r requirements.txt
mkdir -p db
python -m unittest discover -s tests -p '*.py'
```

Base c191dda avant modifications, 14 tests réussis. Fixtures TPB à créer dans un répertoire temporaire. Ne jamais fournir une racine de production. Pour reproduire l'audit, comparer les SHA de PORTING_MAP.md par git diff --name-status et git ls-tree -r.
