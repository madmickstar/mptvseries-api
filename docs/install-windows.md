# Installing on Windows

[Back to the README](../README.md)

## Requirements

- [Python 3.10 or newer](https://www.python.org/downloads/). Tick "Add python.exe to PATH" when installing.
- The project files: clone the repository, or use **Code → Download ZIP** on GitHub and unpack it.
- An API key for your [metadata provider](../README.md#metadata-providers).
- A [certificate](../README.md#pki-certificates).

## Install

1. Double-click `install.bat`. It creates `.venv`, installs the app and creates `.env`.
2. Edit `.env` and set your provider and API key.
3. Put `cert.pem` and `key.pem` in `certs\`.
4. Double-click `start.bat`.
5. Open `https://localhost:8443/` to check the provider status on the settings page.

Allow inbound TCP 8443 in Windows Firewall if MediaPortal is on another machine.

`start.bat` passes extra options to `serve`, for example `start.bat --port 9443`.

To run other commands, use the copy inside the virtual environment, from the app folder:

```bat
.venv\Scripts\mptvseries-api check
```

(`check` tests TheTVDB only.)

## Start automatically with Task Scheduler

Create a task (not a "basic task") with:

- **General:** "Run whether user is logged on or not", using an account that can write to the app folder.
- **Triggers:** At startup.
- **Actions:** Start a program. Program: the full path to `start.bat`. Arguments: `/scheduled`.
- **Settings:** untick "Stop the task if it runs longer than", which otherwise ends the proxy after 3 days.
  Optionally set it to restart on failure.
- **Conditions:** on a laptop, untick "Start the task only if the computer is on AC power".

Logs are in `logs\mptvseries_api.log`. If it never gets that far, look in `logs\startup-error.log`.

## Updating

Stop the task or close the `start.bat` window, update the files (`git pull`, or unpack the new ZIP over the
folder), run `install.bat` again, then start it. Your `.env`, `certs\` and `.cache\` are kept.
