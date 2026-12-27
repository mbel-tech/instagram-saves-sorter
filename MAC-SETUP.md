# Instagram sorter on a Mac: setup guide

This puts the sorter on your Mac. It sorts your Instagram saved posts into boxes (Places, Food and recipes,
Workouts, Shopping, Films and series, and more). It runs only on your Mac. Nothing is ever posted, liked or
changed on Instagram.

**Time:** about 45 minutes of your time, plus waiting for Instagram's export (a few hours to 2 days).
Steps 1 to 6 are the sorter. Step 7 is the phone page (about 20 minutes). Step 8 is the Recipes Google Doc
(about 15 minutes).

**You need:**
- A Mac with macOS 13 or newer (Apple Silicon or Intel both work).
- Firefox, logged in to Instagram.
- About 5 GB of free disk space.
- A Claude API key with a few dollars of credit (step 3).

---

## 1. Ask Instagram for your export (do this first, it takes a while)

1. On instagram.com or in the app: **Settings → Accounts Center → Your information and permissions →
   Download your information**.
2. Choose **Download or transfer information**, pick your Instagram account, then **Some of your information**.
3. Tick **Saved** only. Choose **Download to device**.
4. Set **Format: JSON** (not HTML). Date range: **All time**. Press **Create files**.
5. Instagram emails you when the zip is ready. Download it. Keep the zip as it is: don't unzip it.

You don't need any collections. Your saves all come in to **To sort**, and the AI files them into boxes.

## 2. Log in to Instagram in Firefox

The sorter uses this login only after you turn it on: Settings, **Instagram login**. Until then it reads only the
captions in your export, and the weekly check does nothing.

Open Firefox on the Mac, go to instagram.com and log in. Stay logged in. The sorter reads that login to look at
one post at a time, slowly (one every 12 to 15 seconds). It never stores your password.

## 3. Get a Claude API key

The AI part (reading each post's caption, speech and on-screen text) uses Claude. It costs about
**$1 per 1,000 posts**, paid from your own credits.

1. Go to https://console.anthropic.com and sign up or log in.
2. **Billing**: add $5 of credit.
3. **Settings → Limits**: set a monthly spend limit (for example $10). The sorter stops by itself when it runs out.
4. **Settings → API keys → Create key**. Name it "sorter". Copy the key (it starts with `sk-ant-`).
   Keep this page open: you paste the key in the next step.

## 4. Install the sorter (one command)

1. Open **Terminal** (press Cmd+Space, type Terminal, press Enter).
2. Paste this line and press Enter:
   ```
   curl -fsSL https://raw.githubusercontent.com/mbel-tech/instagram-saves-sorter/main/mac/install.sh | bash
   ```
3. Answer what it asks:
   - **Your Mac password** (only if Homebrew is missing; typing shows nothing, that's normal).
     Homebrew is a free tool that installs Python, ffmpeg and git.
   - **The Claude API key** from step 3. Paste it and press Enter. It goes into your Mac's Keychain, not a file.
   - **Start the sorter when you log in?** y or n, as you like.
   - **Weekly check?** y turns on a Sunday 10:00 check for new saves (read-only, slow). n is fine too.
4. Wait. The download is about 2 GB and takes 10 to 20 minutes.
5. At the end your browser opens the sorter at http://127.0.0.1:8765.

What you get:
- The code in `~/instagram-sorter`.
- Your library in `~/Library/Application Support/instagram-sorter`.
- **Instagram sorter** on your Desktop: double-click it to start the sorter. Close its Terminal window to stop it.
- A `py` command in Terminal, so the sorter's own tips (`py -m sorter ...`) work as written.

## 5. Import your export

1. In the sorter, open **Settings** (top bar).
2. Drop the Instagram zip on the **Import** box.
3. Your saves appear in **To sort**. Twelve empty boxes are made for you (Places, Food and recipes, Workouts,
   Shopping, Films and series, Books, Videogames, Podcasts, DIY ideas and tutorials, Online resources, AI, Repos).

## 6. Let it read

Reading starts by itself after the import. The home page shows how far it is and how long is left.
Leave the Mac on and the sorter running (overnight is fine). Keep the Mac from sleeping: **System Settings →
Displays → Advanced → Prevent automatic sleeping when the display is off**, or plug it in.

- Posts the AI is sure about go into their box by themselves. The rest wait in **To sort**, grouped:
  press **File 37** to file a whole group at once.
- First, the AI reads only the captions (fast, no Instagram requests). Then it downloads the rest one by one.
- If Instagram pushes back (a login check, "too many requests"), the sorter pauses at once. Open instagram.com in
  Firefox, clear any check, wait a day, then press **Resume**.
- You can rename, move, merge or delete boxes at any time, and make your own.

**Leave alone** (on a box's page, under **Box settings and export**): the AI never reads, tags or checks the posts in that box. Use it for
inspiration boards you want kept as they are.

---

## 7. The phone page and iPhone widget (optional, about 20 minutes)

The sorter can upload a read-only copy of your boxes to a free Cloudflare page, locked so only you can open it.
Nothing on the phone can change Instagram.

**7a. Run the phone script.** In Terminal:
```
bash ~/instagram-sorter/mac/setup-phone.sh
```
It installs Node.js, opens Cloudflare in the browser (make a free account if you have none, then press **Allow**),
asks for a page name (for example `my-saves`), and tells the sorter that name.

**7b. Lock the page. Do this before you press Publish.**
1. Go to https://dash.cloudflare.com → **Workers & Pages** → your project → **Settings** → **General** →
   **Access policy** → **Enable**.
2. Open **Zero Trust** (choose the **Free** plan if asked) → **Access** → **Applications**. Edit the application
   Cloudflare just made for your project:
   - Add a second public hostname: `<your name>.pages.dev` (the bare address).
   - Policy: action **Allow**, include **Emails** = your email.
   - Login method: **One-time PIN**. Session duration: 1 month. Save.
3. Check it in a **private Safari window**: `https://<your name>.pages.dev` and `https://test.<your name>.pages.dev`
   must both ask for your email and a code. If either shows anything else, stop and fix step 2.

**7c. Connect the tap store** (so taps on the phone come back to the Mac):
In Cloudflare: **Workers & Pages** → your project → **Settings** → **Bindings** → **Add** → **KV namespace**.
Variable name `TAPS`, namespace `<your name>-taps`, for **Production**. Save.

**7d. Publish.** In the sorter press **Publish to phone** on the home page. After that it publishes by itself
when a reading run finishes. On the iPhone open `https://<your name>.pages.dev` in Safari, log in with the
emailed code, then **Share → Add to Home Screen**.

**7e. The Home Screen widget.**
1. In Cloudflare **Zero Trust** → **Access** → **Service credentials** → **Service Tokens** → **Create**. Name it
   "saves widget", duration non-expiring. Copy the **Client ID** and **Client Secret** (the secret is shown once).
2. Edit your Access application → **Policies** → **Add a policy**: action **Service Auth**, include that service
   token. Keep the email policy.
3. Check it's still locked. In Terminal:
   `curl -I https://<your name>.pages.dev/data/phone/index.json` must answer with a redirect to Cloudflare's login.
4. On the iPhone install **Scriptable** (free, App Store). Make a new script named **Saves**. Paste the contents of
   `widget/saves.js` from https://github.com/mbel-tech/instagram-saves-sorter (open the file, press **Raw**, copy all).
5. Run it once in Scriptable. Paste the page address, the Client ID and the Client Secret. They stay on the phone.
6. Long-press the Home Screen → **+** → **Scriptable** → **medium** size. Tap the widget, choose script **Saves**.

---

## 8. Your Recipes Google Doc (optional, about 15 minutes)

Every recipe the sorter finds is already a `.md` file in
`~/Library/Application Support/instagram-sorter/recipes`. This step also keeps a Google Doc of them up to date,
so a Claude project can read your recipes. It makes **your own** Doc. It never touches anyone else's Doc.

1. Go to https://console.cloud.google.com and make a project, for example "sorter recipes".
2. **APIs and Services → Library**: turn on **Google Docs API**.
3. **Google Auth Platform**: fill in Branding (app name, your Gmail), Audience **External**, and add your Gmail as a
   test user. Press **Publish app** if you can (in Testing, Google ends the sign-in after 7 days).
4. **Clients → Create client**, type **Desktop app**. Download the JSON. Save it as
   `~/Library/Application Support/instagram-sorter/google_client.json`
   (in Finder: Cmd+Shift+G, paste `~/Library/Application Support/instagram-sorter`, drop the file there and rename it).
   Never paste it anywhere else.
5. In Terminal: `py -m sorter recipes-doc setup`. Sign in in the browser. Google may say the app is unverified:
   it is yours, so press **Continue**.
6. The Doc is called "Recipes". Rename it in Google Docs (for example "Recipes (yours)"): the sorter finds it by
   its id, so the name can change.
7. To use it in a Claude project: share the Doc (Viewer is enough), then add it to the project's Files.

If the sorter's Settings page says the Google sign-in has run out, run `py -m sorter recipes-doc setup` again.

---

## Every day

- **Start:** double-click **Instagram sorter** on the Desktop. **Stop:** close its Terminal window (or Ctrl+C).
- **Update:** Settings → **Update and restart**. Or in Terminal: `cd ~/instagram-sorter && git pull`, then restart.
- **Weekly check on or off:** Settings page, or `py -m sorter schedule on` / `py -m sorter schedule off`.
- **Your own box setup:** copy `~/instagram-sorter/box_setup.starter.json` to
  `~/Library/Application Support/instagram-sorter/box_setup.json` and edit that copy. Editing files inside
  `~/instagram-sorter` blocks the Update button.
- **Backups** are made by themselves (before every import and update, and daily while reading).
  `py -m sorter restore --list` shows them.

## If something goes wrong

| What you see | What to do |
|---|---|
| "Could not read your Instagram login from Firefox" | Open Firefox, log in to instagram.com, then press **Check now** or **Understand all**. If you use another browser, add `"browser": "chrome"` (or `"safari"`) to `settings.json` in the library folder. Safari also needs Terminal to have **Full Disk Access** (System Settings → Privacy & Security). |
| "Claude could not sign you in" | Run the installer again with a new key: `SORTER_NEW_KEY=1 bash ~/instagram-sorter/mac/install.sh` |
| Reading stopped and the message mentions credit or billing | Add credit in the Claude Console, then press **Understand all**. |
| `py: command not found` | Open a new Terminal window. Or use `~/instagram-sorter/.venv/bin/python -m sorter` instead of `py -m sorter`. |
| The install stopped half way | Run the same `curl ... | bash` line again. It carries on where it stopped. |
| Port 8765 is busy | The sorter is already running: open http://127.0.0.1:8765. |

The full manual (every feature) is in `README.md`. Where it says `%LOCALAPPDATA%\instagram-sorter`, on the Mac that
is `~/Library/Application Support/instagram-sorter`.
