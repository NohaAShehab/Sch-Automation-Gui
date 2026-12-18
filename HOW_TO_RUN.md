# How to run ITI Schedule

ITI Schedule is a desktop app. You can open a file and preview the sessions without an ITI account. To verify or write sessions, you need internet access and an authorized ITI Management System account.

## 1. Download the app

1. On GitHub, choose **Code → Download ZIP**. Extract the ZIP to a writable folder, such as Documents. You do not need Git.
2. Open the extracted folder containing **`iti_gui.py` and `requirements.txt`**. Keep the `iti_*.py` files together.
3. Follow the instructions for [Windows](#windows) or [Linux](#linux). Use a desktop session, not a terminal-only server.

## Windows

**First time:** Install 64-bit [Python for Windows](https://www.python.org/downloads/windows/) (Python 3.12 or 3.13 recommended). Include Tcl/Tk and the Python launcher if the installer offers them. In the app folder, click the File Explorer address bar, type `powershell`, and press Enter.

Run these commands one at a time:

```powershell
py -3 -m venv iti-env
.\iti-env\Scripts\python.exe -m pip install --upgrade pip
.\iti-env\Scripts\python.exe -m pip install -r requirements.txt
.\iti-env\Scripts\python.exe -m playwright install chromium
```

**Start the app** from PowerShell in the same folder, now and on later visits:

```powershell
.\iti-env\Scripts\python.exe iti_gui.py
```

If `py` isn't recognized, try `python --version`. If it shows a suitable Python 3 version, use `python -m venv iti-env` for the first command. You don't need to activate the environment or change PowerShell's execution policy.

## Linux

**First time:** Open a terminal in the app folder. On Ubuntu 24.04 or Debian 12, run:

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-tk xdg-utils
python3 -m venv iti-env
./iti-env/bin/python -m pip install --upgrade pip
./iti-env/bin/python -m pip install -r requirements.txt
./iti-env/bin/python -m playwright install --with-deps chromium
```

The last command may ask for administrator permission to install browser libraries. Run the app as your normal user.

On other distributions, install Python 3.11 or newer, Tkinter, `venv`, and `xdg-utils` with your package manager. Run the `venv` and `pip` commands above. If Playwright doesn't support automatic system dependency installation on your distribution, install the browser libraries separately and run `./iti-env/bin/python -m playwright install chromium`. See [Playwright's supported systems](https://playwright.dev/python/docs/intro#system-requirements).

**Start the app** from the same folder, now and on later visits:

```bash
./iti-env/bin/python iti_gui.py
```

## 2. Preview and verify a schedule

1. Select **Change file** (`Ctrl+O`). A missing-file message on first launch just means you haven't selected a schedule yet.
2. Choose Excel (`.xlsx`, `.xlsm`, `.xls`, `.xlsb`), OpenDocument (`.ods`, `.odp` with editable tables), or UTF-8 CSV. Review the rows and instructor names. After editing the file, use **Reload** (`Ctrl+R`).
3. Enter your ITI username and password. Leave **Verify only** selected and click **Verify schedule**. A Chromium window opens. Leave it open until the run finishes.
4. In **Summary → Verification**, select a row and click **View comparison**. **Already in ITI** confirms the session exists. **Details: Not verified** means the app couldn't confirm every field, not that you need to add the session again.

**Write sessions changes live ITI data.** It saves new sessions and links missing instructors automatically. Search only filters the preview. To try one write, select **Limit writes to** and enter `1`. For existing sessions, choose **Keep ITI session** unless you intend to replace the saved details. Stopping does not undo earlier saves.

## Example schedule

To try the preview, save the following as `example.csv` in a text editor. These values are fictional. Replace them with your actual ITI values before connecting.

```csv
program,intake,branch,track,date,time,course,type,instructors,mode,room
Example Program,Intake 1,Example Branch,Example Track,2027-01-10,09:00-12:00,Sample Course,Lecture,Alex Example,Online,
Example Program,Intake 1,Example Branch,Example Track,2027-01-10,12:30-15:30,Sample Course,Lab,Alex Example; Sam Example,Offline,Lab 1
```

Use `YYYY-MM-DD` dates and one of `09:00-12:00`, `12:30-15:30`, or `16:00-19:00`. A lecture takes one instructor. For labs, separate names with `;` or `,` in the same cell. In raw CSV, put double quotes around any field containing a comma. Leave `room` blank to allow any room.

## Troubleshooting

- **File not found:** Check that your terminal is in the folder containing `iti_gui.py` and `requirements.txt`, not the outer ZIP folder.
- **Missing Python module:** Rerun the `pip install -r requirements.txt` command for your OS using the `iti-env` Python shown above. Don't copy an environment between computers.
- **Missing Tkinter:** On Ubuntu/Debian install `python3-tk`. On Windows, modify the Python installation to include Tcl/Tk.
- **Chromium executable missing:** Rerun the Playwright installation command for your OS. Installing Google Chrome alone doesn't install Playwright's browser.
- **Login or verification problem:** Check that you can sign in to ITI and access the selected track. Read **Activity** and **Summary** before retrying.

Keep your schedules, backups and `output/` folder private. Reports, screenshots and saved ITI pages can contain personal information. See the [README](README.md) for duplicate handling, instructor conflicts and name corrections.
