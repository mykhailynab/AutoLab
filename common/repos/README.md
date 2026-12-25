# repos/

Copies (clones) of your project's repositories that agents may change. The originals stay untouched; a human moves over what worked.

```bash
git clone /path/to/original common/repos/NAME        # from the lab's folder
```

- `lab.py sync` commits each of them and sends the commits along with the lab's own code. A run finds them at `$CODE/common/repos/NAME`, fixed at the state
  of the sync. Install nothing from them in editable mode on the server; put them on the path instead: `PYTHONPATH=$CODE/common/repos/NAME python3 ...`.
- They are not part of the lab's own git repository (see `.gitignore`). Files above 5 MB and what their `.gitignore` names are not sent.
- Submodules are not sent. Clone each of them here on its own.
