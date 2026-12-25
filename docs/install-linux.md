# Installing on Linux

[Back to the README](../README.md)

The app is installed in `/opt/mptvseries-api` with its own virtual environment in `.venv`. Commands are run as
`.venv/bin/...`, so there is nothing to activate and nothing is installed into the system Python.

## Requirements

- Python 3.10 or newer, `git`, and venv support (Debian/Ubuntu: `sudo apt install python3-venv git`).
- An API key for your [metadata provider](../README.md#metadata-providers).
- A [certificate](../README.md#pki-certificates).

## Install

```bash
sudo git clone https://github.com/madmickstar/mptvseries-api.git /opt/mptvseries-api
sudo chown -R "$USER": /opt/mptvseries-api      # yours for now; the service account takes over below
cd /opt/mptvseries-api
python3 -m venv .venv
.venv/bin/pip install -e .
cp .env.example .env                            # then set your provider and API key
# put cert.pem and key.pem in ./certs
.venv/bin/mptvseries-api check                  # TheTVDB only: tests the config and key
.venv/bin/mptvseries-api serve                  # Ctrl+C to stop
```

## Run as a service

### 1. Create the service account

A system user with no login shell, which owns the app folder:

```bash
sudo useradd --system --home-dir /opt/mptvseries-api --shell /usr/sbin/nologin mptvseries
sudo chown -R mptvseries:mptvseries /opt/mptvseries-api
sudo chmod 600 /opt/mptvseries-api/.env /opt/mptvseries-api/certs/key.pem
```

The account needs to write to the folder: the settings GUI saves `.env`, and logs and cache are kept there.

### 2. Install the service

The unit file runs `/opt/mptvseries-api/.venv/bin/mptvseries-api serve` as `mptvseries`.

```bash
sudo cp /opt/mptvseries-api/deploy/systemd/mptvseries-api.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now mptvseries-api
systemctl status mptvseries-api
journalctl -u mptvseries-api -f
```

If you install somewhere else, or use another account, edit `User`, `Group`, `WorkingDirectory` and
`ExecStart` in the unit file to match.

## Running commands after the handover

Run them from the app folder as the service account, using the virtual environment:

```bash
cd /opt/mptvseries-api
sudo -u mptvseries .venv/bin/mptvseries-api check
```

## Updating

```bash
cd /opt/mptvseries-api
sudo -u mptvseries git pull
sudo -u mptvseries .venv/bin/pip install -e .
sudo systemctl restart mptvseries-api
```
