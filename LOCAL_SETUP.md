# Running Pelican locally

How to install and run the tile server and the viewer on one machine, with
the Starling case database, so that you can open the viewer in a browser and
search for a case.

Every command below was run on macOS with Python 3.15, Node 26 and Docker.

## Where things are

These instructions assume the Starling workspace sits next to this
repository. Set these two variables in every terminal you use (adjust the
paths if yours differ):

```bash
P=~/IdeaProjects/pelican               # this repository
W=~/IdeaProjects/starling-workspace    # the Starling workspace
```

| What | Where |
|:--|:--|
| Clinical slides (12 cases, 27 slides) | `$W/pelican/test-cases/clinical` |
| Teaching slides (10 cases, 10 slides) | `$W/pelican/test-cases/edu` |
| Research slide (multi-frame OME-TIFF) | `$W/slides/research` |
| Database settings (port, user, password) | `$W/starling/auth-system/.env` |
| Schema migrations | `$W/starling/auth-system/src/main/resources/db/migration` |
| Seed data (patients, cases) | `$W/starling/seed` |

## 1. Install (once)

```bash
cd $P
python3 -m venv .venv
source .venv/bin/activate
pip install -e . -e sources/openslide -e sources/tifffile -e 'utilities/server[jwt,db,test]'

cd $P/digital-viewer
npm install
```

Keep the quotes around `'utilities/server[jwt,db,test]'`: without them zsh
stops with "no matches found".

Do not install with the `[common]` or `[all]` extras. They take the slide
readers from PyPI, and pip then stops with "ResolutionImpossible".

The viewer needs Node 24.22 or later, or Node 26.9 or later (`node --version`).

## 2. Create the database (once)

Start Postgres. It listens on port 5433:

```bash
cd $W/starling/auth-system
docker compose up -d postgres
```

Create the tables:

```bash
set -a; source $W/starling/auth-system/.env; set +a

docker run --rm \
  -v $W/starling/auth-system/src/main/resources/db/migration:/flyway/sql:ro \
  -e FLYWAY_PASSWORD="$POSTGRES_PASSWORD" \
  flyway/flyway:11 \
  -url="jdbc:postgresql://host.docker.internal:$POSTGRES_PORT/$POSTGRES_DB" \
  -user="$POSTGRES_USER" migrate
```

The last line it prints should be "Successfully applied 13 migrations".

Load the patients and the cases, in this order:

```bash
export PGPASSWORD="$POSTGRES_PASSWORD"
for f in patients/seed-patients.sql wsi/seed-wsi-test-cases.sql wsi-edu/seed-wsi-edu-cases.sql; do
  psql -h localhost -p $POSTGRES_PORT -U $POSTGRES_USER -d $POSTGRES_DB \
       -v ON_ERROR_STOP=1 -q -f $W/starling/seed/$f
done
```

Check the result:

```bash
psql -h localhost -p $POSTGRES_PORT -U $POSTGRES_USER -d $POSTGRES_DB -Atc \
  "select count(*) from wsi.cases; select count(*) from wsi.slides; select count(*) from wsi_edu.slides"
```

It should print 12, 27 and 10.

**The data lives inside the container.** The compose file gives Postgres no
volume, so `docker compose down` (or removing the container) deletes the
database, and you then repeat this whole step. To stop the database and keep
its data, use `docker compose stop postgres`; to start it again, use
`docker compose start postgres`.

## 3. Run

Terminal 1, the database (skip if `docker ps` already shows
`starling-postgres`):

```bash
cd $W/starling/auth-system && docker compose start postgres
```

Terminal 2, the tile server:

```bash
cd $P && source .venv/bin/activate
set -a; source $W/starling/auth-system/.env; set +a
export LARGE_IMAGE_SERVER_STORAGE_DB_URL="postgresql://$POSTGRES_USER:$POSTGRES_PASSWORD@localhost:$POSTGRES_PORT/$POSTGRES_DB"

large_image_server \
  --image-dir $W/slides/research \
  --clinical-root $W/pelican/test-cases/clinical \
  --edu-root $W/pelican/test-cases/edu \
  --port 8000
```

It prints two warnings that JWT authentication is disabled. That is normal
on your own machine.

Terminal 3, the viewer:

```bash
cd $P/digital-viewer && npm run dev
```

It opens <http://localhost:5173/> in your browser.

## 4. Use

- **Search for a case.** Type in the search box. A case is found when what
  you typed occurs in its case ID, in its patient's name, or in its
  diagnosis; letter case does not matter. Try `S26`, `Oquuski` or
  `carcinoma`.
- **Teaching cases** (`EDU26-00001` to `EDU26-00010`) are found the same
  way, by case ID or diagnosis; they have no patient. Try `EDU26` or
  `glioblastoma`. Clinical cases are listed first, and the search shows 20
  cases at most.
- **Open a slide directly**, without the search:
  `http://localhost:5173/?slide=<slide ID or file name>`, for example
  <http://localhost:5173/?slide=S26-0001_A1_S1> or
  <http://localhost:5173/?slide=KID-MED-034.ome.tif>
- **Open a slide at a place** by adding `&box=x,y,width,height`, in pixels of
  the scan at full resolution from the slide's top-left corner, for example
  <http://localhost:5173/?slide=S26-0001_A1_S1&box=20480,10240,512,512>. The
  columns `x0,y0,w,h` of a StrixQC `regions.csv` are these four numbers.
- **Focus map.** The button at the bottom left draws a
  [StrixQC](https://github.com/OpenPathologyFoundation/StrixQC) focus map over
  the slide. Make the maps with StrixQC, giving the slide ID as the name
  (`python -m strixqc.focusmap <slide file> <folder> --id S26-0001_A1_S1`), and
  start the tile server with `--focusmap-dir <folder>`. A map made from another
  version of the slide file is refused. Maps can also be kept in the database:
  see "Focus maps" in `utilities/server/README.md`.
- **The API** is described at <http://localhost:8000/docs>.

## 5. Test

```bash
cd $P/utilities/server && pytest tests/ --override-ini addopts=
cd $P/digital-viewer && npm test
```

Six of the viewer's tests talk to a tile server on port 8000 and need
`KID-MED-034.ome.tif` in its `--image-dir`. They run when the tile server is
started as in step 3, and are skipped when no tile server is running.

To check for known vulnerabilities and for newer releases of what is
installed:

```bash
cd $P/digital-viewer && npm audit && npm outdated
cd $P && pip install pip-audit && pip-audit --skip-editable && pip list --outdated
```

Three results are expected and need no action:

- `pip-audit` reports one advisory against Pillow (GHSA-rr9w-vmjp-9cg9, a
  crash in `ImageMath`). No fixed Pillow exists yet and nothing here calls
  `ImageMath`.
- `pip list --outdated` lists the `large-image` packages (they are this
  repository, installed from source) and `zarr`, which is held below 3.5
  because 3.5 cannot read OME-TIFF slides through `tifffile`.
- `npm outdated` lists TypeScript 7. The viewer stays on TypeScript 6 until
  `svelte-check` supports 7 without extra configuration.

GitHub runs the two audits every Monday (`.github/workflows/audit.yml`), and
Dependabot opens pull requests for new releases (`.github/dependabot.yml`).

## 6. Get new work from the cloud branches

```bash
cd $P && git pull
```

Then restart the tile server (Terminal 2). The install is editable, so there
is nothing to reinstall for a change to Python code. Run `npm install` again
only when `digital-viewer/package.json` changed, and the `pip install` line
of step 1 only when a `setup.py` changed.

How a version is released is in [RELEASING.md](RELEASING.md).

## 7. Stop

Press Ctrl+C in Terminals 2 and 3. Stop the database with:

```bash
cd $W/starling/auth-system && docker compose stop postgres
```

## When something goes wrong

| What you see | Cause | What to do |
|:--|:--|:--|
| Requests hang for 30 seconds, then `PoolTimeout: couldn't get a connection` in the tile server's console | The database is not running | Terminal 1 of step 3 |
| `relation "wsi.cases" does not exist` | The database was created anew and has no tables | Step 2 |
| The search finds nothing, and the viewer shows no cases | The tile server was started without `LARGE_IMAGE_SERVER_STORAGE_DB_URL` | Start it as in step 3 |
| `Attribute "app" not found in module "large_image_server"` | The command `uvicorn large_image_server:app` does not exist | Use `large_image_server ... --reload`, or `uvicorn large_image_server:create_app --factory` |
| `ResolutionImpossible` during `pip install` | The `[common]` or `[all]` extra was used | Use the `pip install` line of step 1 |
| `zsh: no matches found: utilities/server[...]` | The quotes are missing | Put the argument in single quotes |
| `unrecognized arguments: --cov-report` from pytest | The coverage options in `tox.ini` | Add `--override-ini addopts=` |
| An OME-TIFF fails with "axes and shape do not match access pattern" | zarr 3.5 is installed | `pip install 'zarr<3.5'` |
| `large_image_server: command not found`, or an old version runs | The virtual environment is not active | `source $P/.venv/bin/activate` |
