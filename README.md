# CEO LinkedIn Finder (UI)

This is a simple local web UI for `find_ceo_linkedin.py`.

## Run it

From this folder:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
streamlit run app.py
```

Then open the browser tab Streamlit prints.

## Publish it as a website (get a link)

You’ll need to deploy it on a hosting provider (the app makes outbound web requests to Startpage).

### Option A: Streamlit Community Cloud (simplest)

- Create a GitHub repo and put the contents of this `ceo-linkedin-ui/` folder in it
- On Streamlit Community Cloud, deploy that repo
- Set the app file to `app.py`
- You’ll get a public URL you can share

### Option B: Render (simple, works well)

- Create a GitHub repo and push this folder
- In Render, click **New +** → **Web Service** → connect the repo
- Render will detect `render.yaml` / `Dockerfile` and deploy
- You’ll get a public URL

## Input CSV

Your CSV should have at least one of these columns:
- `Name` (company name)
- `Domain` (company domain)

You can override column names in the UI.

