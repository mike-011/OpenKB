# Run OpenKB CE in a container

One command builds OpenKB CE with the web interface, the REST API and the
connectors (S3, Google Drive, OneDrive) and starts it. You need Docker with
compose and a clone of the repository, nothing else: no Python, no Node.js.

```bash
git clone https://github.com/mike-011/OpenKB.git && cd OpenKB
echo "OPENKB_API_TOKEN=$(openssl rand -hex 24)" > .env
echo "LLM_API_KEY=your-key-here" >> .env
docker compose up --build -d
```

Open <http://127.0.0.1:7566/>. The page asks once for the token from `.env`.

There is no ready image to download yet; the first build takes a few minutes.

## Where your data is

Everything is under `/data` in the volume `openkb-ce_data`: the knowledge bases in
`/data/kbs`, settings and keys in `/data/.config/openkb`. It stays when the
container is replaced. `docker compose down` keeps it, **`docker compose down -v`
deletes it**.

To see the files in a folder of your own, use the folder in place of the volume
and run the container as yourself:

```yaml
# compose.override.yaml
services:
  openkb:
    user: "1000:1000"        # your ids: `id -u` and `id -g`
    volumes: ["./data:/data"]  # create the folder first: mkdir data
```

## The command line

```bash
docker compose exec openkb openkb --kb-dir /data/kbs/my-kb status
docker compose cp ~/papers openkb:/data/papers
docker compose exec openkb openkb --kb-dir /data/kbs/my-kb add /data/papers
```

Copied files keep their permissions, and the container is not root: a file that only you
can read must be opened first (`chmod -R a+rX ~/papers`).

## A model on your own computer

Inside the container `127.0.0.1` is the container itself. A model server on the
same computer is `host.docker.internal`, for example for Ollama in `.env`:

```bash
OLLAMA_API_BASE=http://host.docker.internal:11434
```

On Linux the model server must also listen on more than `127.0.0.1`; for Ollama
set `OLLAMA_HOST=0.0.0.0`, and keep its port closed to other computers with your
firewall.

## Settings

Any variable of [`.env.example`](../.env.example) can stand in `.env`. After a
change run `docker compose up -d` again. Three are special here:

| Variable | Meaning |
| --- | --- |
| `OPENKB_API_TOKEN` | Required. The server listens on all addresses inside the container, and it refuses to do that without a token. |
| `OPENKB_PORT` | The port on your computer, 7566 without it. |
| `OPENKB_ALLOWED_HOSTS` | The names under which the server may be reached, separated by commas. It replaces the built-in list, so name `127.0.0.1` too if you still open the page on this computer: `kb.example.org,127.0.0.1`. |

**Other computers.** The port is open to this computer only. To reach it from
elsewhere, put a proxy with HTTPS in front, set `OPENKB_ALLOWED_HOSTS` to its
name (see the table), and leave `ports` as it is. The token travels with each request, so do not
publish the port without HTTPS.

## Update

```bash
git pull
docker compose up --build -d
```

For a fixed version check out the tag of a release first. Release 0.7.0 has no
`Dockerfile` yet.

## Without compose

```bash
docker build -t openkb-ce .
docker run -d --name openkb --env-file .env -p 127.0.0.1:7566:7566 -v openkb-data:/data openkb-ce
```

## How it is built and checked

The `Dockerfile` has three stages: Node.js builds the interface, `uv` installs
the exact versions of `uv.lock`, and the last stage takes only the result. It
runs as user 1000, not as root. The base images are pinned by digest and
Dependabot updates them.

`.github/scripts/container_check.sh` builds and starts all this and checks it:
the interface and the API answer, the token is needed, a knowledge base survives
a new container. The workflow `Container` runs it when a file changes that the
image depends on. You can run it yourself in a fresh clone.
