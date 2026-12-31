# Local Setup on Linux

This guide mirrors the Mac setup in the [README](../README.md) but uses `apt` and the
PostgreSQL apt repository instead of Homebrew. Tested on Ubuntu 22.04 / Debian 12.

---

## 1. Install prerequisites

```bash
# Python 3.12
sudo apt update
sudo apt install -y python3.12 python3.12-venv python3.12-dev

# Node.js 24 (via NodeSource)
curl -fsSL https://deb.nodesource.com/setup_24.x | sudo -E bash -
sudo apt install -y nodejs

# PostgreSQL 18 with pgvector (add the PGDG apt repository first)
sudo apt install -y postgresql-18 postgresql-18-pgvector libpq-dev
```

---

## 2. Start PostgreSQL and create databases

```bash
sudo systemctl start postgresql
sudo systemctl enable postgresql   # start on boot

# Create the promop role and databases
sudo -u postgres psql \
  -c "CREATE ROLE postgres WITH SUPERUSER CREATEDB CREATEROLE LOGIN PASSWORD 'postgres';" \
  -c "CREATE DATABASE promop_dev OWNER postgres;" \
  -c "CREATE DATABASE promop_test OWNER postgres;"
```

---

## 3. Clone and install Python dependencies

Some data files are stored with [Git LFS](https://git-lfs.com). Install it before cloning
(`brew install git-lfs`, or `sudo apt install git-lfs` on Ubuntu). Without it those files are
small text pointers and tests that read them fail. In an existing clone, run
`git lfs install` and then `git lfs pull`.

```bash
git lfs install
git clone https://github.com/phrame-org/promop.git
cd promop
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

---

## 4. Apply migrations

```bash
DATABASE_URL="postgresql://postgres:postgres@localhost:5432/promop_dev" DEBUG=True \
  .venv/bin/python manage.py migrate
```

---

## 5. Create a superuser

```bash
ADMIN_PASSWORD=yourpassword \
DATABASE_URL="postgresql://postgres:postgres@localhost:5432/promop_dev" DEBUG=True \
  .venv/bin/python manage.py setup_admin
```

---

## 6. Run the backend

```bash
DATABASE_URL="postgresql://postgres:postgres@localhost:5432/promop_dev" \
  DEBUG=True \
  .venv/bin/python manage.py runserver
```

The API is available at `http://localhost:8000/api/v1/`.

---

## 7. Run the frontend

```bash
cd frontend
npm ci
VITE_API_PROXY_TARGET=http://localhost:8000 npm run dev
```

The UI is available at `http://localhost:3000`. The dev server forwards `/api` and `/o` to
`VITE_API_PROXY_TARGET`, which defaults to `http://localhost:9200`, so set it to the address
of the backend you started above.

---

## Running tests

```bash
DATABASE_URL="postgresql://postgres:postgres@localhost:5432/promop_test" DEBUG=True \
  .venv/bin/python manage.py test omop_core patient_portal --verbosity=2 --noinput
```

---

## Connecting to PostgreSQL

The `psql` binary on Ubuntu is at the standard path, so no `PATH` prefix is needed:

```bash
psql -U postgres -d promop_dev
```

Everything else — migrations, sample data, the API — works the same as described in the
[README](../README.md) and [quickstart](quickstart.md).
