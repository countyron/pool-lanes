# Pool lanes scheduled scraper

Files to add to the repository:

- `.github/workflows/refresh-lanes.yml`
- `scraper.py`
- `requirements.txt`
- `data/.gitkeep`

The workflow runs every 30 minutes and can also be started manually from GitHub Actions.
It launches Chromium, reads each Northern Beaches Council lane table, and writes:

- `data/outdoor.json`
- `data/indoor.json`
- `data/warringah.json`
- `data/status.json`

A failed source does not overwrite that source's last successful JSON file. If all three
sources fail, the workflow fails, making the anti-bot block visible in Actions.

After adding these files, enable repository workflow write access under:
Settings > Actions > General > Workflow permissions > Read and write permissions.

The existing index.html still needs to be changed to read `./data/*.json` instead of the
Google Apps Script proxy. Do not remove the current fallback data until the first workflow
run has successfully produced all three JSON files.
