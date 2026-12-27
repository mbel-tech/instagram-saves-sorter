<p align="center"><img src="assets/goose.svg" width="120" alt="A goose holding a bookmark"></p>

# instagram-saves-sorter

A private sorter for your Instagram saved posts. It runs only on your own computer, and your library never leaves it.

It imports Instagram's data export, shows your collections and a "To sort" inbox, lets you give boxes a type (places, workouts, shopping, furniture, tattoo artists, online resources, films and TV, books and articles), fills a catalogue card per post, maps places, and can **understand** a post: it downloads it on your computer, transcribes what is said, reads on-screen text and comments, and asks Claude to fill the card, find dates (markets, guest spots), suggest a box, and spot duplicates.

**Guides:** [USER-GUIDE.md](USER-GUIDE.md) (everyday use), [WINDOWS-SETUP.md](WINDOWS-SETUP.md) and [MAC-SETUP.md](MAC-SETUP.md) (one-command installs).

## Get your export
In Instagram, open **Accounts Center → Your information and permissions → Download your information**. Choose your Instagram account, pick **Saved** (or everything), and set the format to **JSON** (HTML will not work). Instagram emails you when the zip is ready.

## Run it on Windows
1. Install [Python 3.12+](https://www.python.org/downloads/) and tick "Add python.exe to PATH".
2. In a terminal in this folder:
   ```
   py -m pip install -e .
   py -m sorter
   ```
3. Open http://127.0.0.1:8765, go to **Settings** and drop your export zip on the Import box.

**On a Mac**, follow [MAC-SETUP.md](MAC-SETUP.md) instead: one command installs everything. On Linux, use `python3` instead of `py`.

Your library is stored in `%LOCALAPPDATA%\instagram-sorter\library.db` on Windows and `~/Library/Application Support/instagram-sorter/library.db` on a Mac and `~/.instagram-sorter/library.db` elsewhere. Set `SORTER_DATA_DIR` to put it somewhere else, and `SORTER_PORT` to change the port.

Re-importing a newer export is safe: new posts are added, and nothing you set is changed.

**Box setup.** `box_setup.json` in this folder gives collections their type, puts collections inside another box (for example city collections inside "Altri posti") and marks boxes to **Leave alone** (inspiration boards that should never be read by AI or checked for duplicates). It is applied only when an import first brings a collection in, so what you change in the app later stays. You can also do all of this on each box's page: its type, **Move this box into**, **Leave alone** and **Show on phone dashboard**.

## Understand posts with AI (optional)
**The Instagram login is off until you turn it on** (Settings, **Instagram login**). While it is off, the sorter never
uses your login: no downloads, no weekly check. It reads only the captions in your export. The home page shows how many
there are and what they cost before you press the button, and **Posts that still need Instagram** lists the posts a
caption couldn't settle, by what is missing. The button **Open N posts without your login** reads those the way a
visitor without an account sees them: speech, on-screen text, photos and about 12 comments each. It is slow on
purpose (about one post every 2 minutes, at most 100 requests an hour and 1,000 a day; `SORTER_PUBLIC_HOURLY_REQUESTS`
and `SORTER_PUBLIC_DAILY_REQUESTS` change that), stops at the first refusal for 24 hours, and carries on after a
restart. Private posts don't open this way. Keep a VPN off while it runs. Posts done from the caption get no picture. The steps below about
downloads apply when the login is on. `SORTER_INSTAGRAM_LOGIN=1` or `0` overrides the setting.

1. Install the extra tools: `py -m pip install -e ".[ai]"` (the first run also downloads the speech model, about 500 MB).
2. Log in to Instagram in **Firefox** on this computer. The tool uses that login to download one post at a time, about every 12 to 15 seconds, and never posts, likes or changes anything. If you use another browser, set `SORTER_BROWSER` (for example `chrome`, though Chrome on Windows often locks its cookies) or export a `cookies.txt` file and set `SORTER_COOKIES` to its path.
3. Sign in to Claude: run `ant auth login` (from the Anthropic CLI), or set `ANTHROPIC_API_KEY`. It uses Claude Haiku, which costs roughly a tenth of a cent per post.
4. That's it: after every import the sorter starts reading all posts it hasn't read yet, in the background, and shows its progress on the home page. You can also press **Understand all** there (or **Stop**), or **Understand this post** on one post. It reads the To sort inbox first, skips posts already done, puts posts that failed last, and carries on by itself if the PC was switched off mid-run. It stops and tells you why if Claude can't sign you in or three downloads in a row fail (log in to Instagram in Firefox again).

   **Captions first.** The export includes each post's caption, hashtags and brand partners. Claude reads those first, a few at a time and without asking Instagram anything, and files every post the caption alone settles. Only the rest are downloaded. Re-import your export once if you imported it before this existed (nothing you changed is lost). Comments are fetched only when Claude says the post won't name the thing, and photo posts go straight to the photo reader. Set `SORTER_CAPTION_FIRST=0` to skip the caption step and `SORTER_CAPTION_WORKERS` (default 8; it waits by itself when Claude says too many at once) for how many captions are read at once.

   While one post is transcribed, read and sent to Claude, the next one is already downloading, so the wait between downloads is used for work (`SORTER_PIPELINE=0` turns that off). Instagram still gets one request at a time.

   Pace for the rest: one post every 12 to 15 seconds, a 5 minute break every 50 posts, and at most about 180 Instagram requests an hour and 2,500 a day (`SORTER_HOURLY_REQUESTS`, `SORTER_DAILY_REQUESTS`). When a budget is spent, the reader rests and carries on by itself. If Instagram pushes back (a login check, "too many requests"), the run pauses at once.

   **Read in this order:** on the home page, choose newest or oldest saves first, newest or oldest posts first (by when the author posted it, worked out from the post's id), and whether the To sort pile goes first. A running read switches after the post it is on. Leave it running overnight. Set `SORTER_AUTO_UNDERSTAND=0` to never start by itself, and `SORTER_BREAK_EVERY` / `SORTER_BREAK_MINUTES` to change the breaks.

   From a terminal instead: `py -m sorter understand` (all posts; `--limit 20` for a few, `--redo` to read them again, `--box 12` only box 12).

Downloads are deleted after each post. Only a small thumbnail and one larger copy of the same picture (at most 1080 pixels wide, in the data folder's `big`, for the scrapbook) are kept; saves in a **Leave alone** or hidden box get no larger copy (set `SORTER_KEEP_MEDIA=1` to keep the videos). Other settings: `SORTER_FETCH_GAP` (seconds between downloads, default 12), `SORTER_WHISPER_MODEL` (default `small`; `medium` is better and slower), `SORTER_MODEL` (default `claude-haiku-5-5`).

Nothing is merged and no box is made without your click. See **Duplicates** in the header for posts that look like the same place, artist, product, title or link.

## Tags
Every post the AI reads gets 3 to 8 short tags (what it is, topic, style, place), reusing your existing tags where
they fit. Posts read before tags existed get them at the end of the next background run, from what was already
read (a small text-only request each, no download), or run `py -m sorter tag`. Posts only in **Leave alone**
boxes are never tagged. On the phone, tap a tag to see every save with it; boxes show their most used tags as
filters; the home screen lists your top tags. Edit tags on a post's page on the PC.

## Address check for places

Every place is checked automatically once it has been read. OpenStreetMap is tried first, which is free. A
place it can't confirm goes to Claude with web search, which uses Claude credits (about a cent a place, up to
three searches). Each place card then shows one of these: *Address confirmed*, *Address differs* (with the
address that was found), *Closed for good*, or *Address not confirmed*. It also gets an "Open in Google Maps"
link so you can look for yourself. Your card is never changed. The only exception: empty map coordinates are
filled in from a confirmed match. If you edit the name or address, the place is checked again. To check every
place that still needs it, run `py -m sorter check-places`. To turn the check off, set
`SORTER_CHECK_PLACES=0`.

## Look-alikes and picture search (optional)
Install the extra once: `py -m pip install -e ".[vision]"` (free; the picture model, about 350 MB, downloads the
first time). Then each publish:
- fingerprints new thumbnails on this PC (nothing is sent anywhere),
- adds a **Looks like** row to each phone card (up to 8 saves that look alike; hidden boxes and merged
  duplicates never show up),
- adds picture words ("sofa", "beach", "fine line tattoo") to search.
  Edit the word list in `sorter/vision_words.txt`.

On the PC, **Search by picture** (on the search page) finds the saves that look most like a photo you upload.
Without the extra, all of this is simply left out.

## Shopping posts with several products
A gift guide or a carousel often shows one product per slide. When the AI reads a Shopping post it lists every
product it sees. In the Shopping box each product is its own entry, with its own status (still want, bought,
dropped). The phone shows one row per product too. The post page has a **Products** section where you can fix a
name, brand, price or shop, or remove a product. Once you change one, a new read keeps your list.

Each product gets its own picture, cut out of its slide or video frame on this PC with YOLO-World (free). The AI
gives a short description of each product ("fountain pen"), and YOLO-World looks for it in the pictures. Install
the extra once: `py -m pip install -e ".[products]"` (needs Git; brings PyTorch, about 1 GB on disk, and the
YOLO-World model, about 25 MB, downloads the first time). Without the extra, or when nothing is found, a product
gets its whole slide as its picture. Posts read before this change get products when you press **Read it again**
on the post.

## Profumi (perfumes inside Shopping)
When the app starts it makes a **Profumi** box inside your Shopping box, once. Perfume posts go into it by
themselves: after each read, and for posts read before. It uses only what the app already saved (summary,
tags, card fields, the products listed, and the caption), so it costs no Claude credits and asks Instagram
nothing. Only posts read as Shopping, or already in a Shopping box, are looked at. Candles and room scents stay
out. A gift guide goes in only when most of its products are perfumes. A post you take out of Profumi is never
put back. Leave alone and hidden boxes are never looked at. If you rename, move or delete Profumi, it is not
made again.

## New saves every week (automatic)
Once you've imported your export, the sorter can pick up new saves by itself. Every Sunday it reads your newest
saves on Instagram, using your Firefox login, puts them in the right boxes (or To sort), reads them with AI and updates your
phone dashboard.

1. Stay logged in to Instagram in Firefox on this PC.
2. Turn on **Instagram login** in Settings, then turn the weekly check on once: `py -m sorter schedule on` (`py -m sorter schedule off` turns it off). It runs
   on Sundays from 10:00, at a random time within 4 hours. If the PC was off, it runs soon after the PC is next on, with you logged in and online.
   You can also turn it on and off on the **Settings** page.
3. Or press **Check for new saves now** on the Settings page, or run `py -m sorter sync`.

What it does and doesn't do:
- It only reads. It never likes, saves, follows or messages anything. Your login is read from Firefox each
  time and is never stored.
- It's small and slow. It reads only your "All saved" feed, page by page, and stops at the first page it
  already knows. That's never more than 5 pages or 30 requests, with 8 to 20 seconds between requests.
- Instagram's web no longer gives out your collection list or a collection's posts (404). The saved feed
  still says which collection ids each post is in, but not their names. The sorter learns which id is which
  box from posts you already have, with no extra request, and files new saves into those boxes. A new save
  in a collection it can't name yet waits (it could be a Leave alone or hidden box, so it never goes to
  To sort). It comes in once the sorter learns that collection, or with your next export.
  To teach it a collection now, open the collection on instagram.com and copy its address, then run
  `py -m sorter collection https://www.instagram.com/you/saved/altri-posti/18037490605750450/` (several
  addresses at once are fine). This sends nothing to Instagram.
- If Instagram shows any sign of trouble (a login or security check, "too many requests", an answer it
  doesn't recognise), it stops at once and shows **Paused** on the home page. It won't try again until you
  log in to instagram.com in Firefox, clear any check, and press **Resume** (or run `py -m sorter sync --resume`).
- This reads Instagram's own web data, which goes against Instagram's terms. Instagram may ask you to confirm
  your login, and the check can stop working when Instagram changes things. Importing an export always keeps
  working as a backup.
- Posts you unsave on Instagram stay here.
- Runs started by the schedule write to `sync.log` in the library folder.

**Test: reading public posts with no Instagram account.** Close the sorter, then run `py -m sorter try-public`. It opens
up to 20 random saves the way a visitor without an account would, and counts how many give speech, on-screen text,
photos and comments. Your login is never read or sent, Claude is not used, and nothing in your library changes. Posts
in a Leave alone or hidden box are never picked. It keeps the slow pace, and at the first refusal it stops and the
sorter asks Instagram nothing for 24 hours. The counts are also saved in `public-test.txt` in the library folder.

## Needs a look
Everything the sorter isn't sure about lands in one list, **Needs a look** in the header, grouped by kind:
comments that disagree on a name, posts that may be in the wrong box, posts with nothing to call them (a place
without a name, a film without a title), and the address check's "address differs", "not found" and "may be
closed". Each row has one-tap answers: **It's right**, **Fix** (type the right value), **Ignore**, and where it
fits a specific button such as "Use "Bar Basso"" or "Move to Films and TV". **Ignore all of these** closes a whole
kind. Answers wait in the same queue as on To sort: the row shows a green "✓ Queued", **Take back** removes it, and
**Apply** at the top does them all with one reload. **Several things here**, the scans and **Look for different
spellings again** act at once. An ignored doubt comes back only if what it was about changes. Posts in Leave alone boxes never get one.

**Moving a post out of an Instagram collection** only hides it there inside the sorter (Instagram is never
changed); the post page says "Hidden from …" with an Undo, and later imports don't put it back.

**Guessed or confirmed.** On each card, a field shows **✓ confirmed** (checked against the map or a catalogue),
**guessed** (filled by the AI, the comments or a lookup) or nothing (typed by you). Nothing automatic ever
changes a field you typed; saving the card, Fix and It's right make a field yours. The phone shows "not
confirmed" beside a guessed address, name or date. Fields filled before this version count as guessed.

## Places and dates

- **What a box is about.** A place box can say which city or country it is about ("Milanazione" is about Milan, Italy; "Giapponesaziooone" about Japan). Set it on the box page, under **Box settings and export**. The city boxes from your export start with the values in `box_setup.json`, set once; anything you change on the box page is kept. The AI is told this when it reads a post, so it writes "Milan" as the city, not "Milanazione".
- **Pin in another city.** When a place's pin is more than 60 km from the city on its card, or fits none of the city or country boxes it's in, it goes to Needs a look with "Move to [the box about that city]" when there is one. Moving also puts that city on the card. A post in two city boxes is fine as long as one fits.
- **A place with no city.** A place in a places box with a name but no city gets a doubt, with the box's city offered.
- **Same place on the map.** Two posts that the address check matched to the same OpenStreetMap place show on the Duplicates page as "Same place on the map". Merging is still your click.
- **Closed for good.** Places that OpenStreetMap marks as closed get a "May be closed for good" doubt for free. On a places box, **Check these are still open** asks Claude's web search about each place. It uses Claude credits, so the page shows how many places and roughly what it costs first, and nothing is sent until you press the button. Each place is asked at most once every three months.
- **Dates a year off.** An event dated more than 180 days before you saved the post was probably meant for the next year: the doubt has a "Move to 2027" button.
- **Event venues.** Guest spots and markets without a pin are looked up on OpenStreetMap after each reading run. Ones it can't find get a doubt, since they can't show on the phone map.

City and venue look-ups use OpenStreetMap only (free, one a second) and happen after "Understand all" has read everything.

## Statuses, filters, near me and trips

- **Statuses** for every kind of box: places (want to go, been, loved, not for me, closed), shopping and furniture (still want, bought, dropped), workouts (to try, tried, in my routine), tattoo artists (to contact, booked, done), as well as films, books, resources and DIY. Set one with a click on the post page or under each post on a box page. Boxes also get status chips to filter by. The AI never sets a status. A place that Needs a look says may be closed has a **Mark it closed** button.
- **Search with filters:** the search page has type, box, city, status and year saved beside the words. **Save this search** keeps it under a name (in Settings, so it survives updates), and saved searches show as chips on the search page. The phone's search has the same filters and can save searches on the phone.
- **Near me (phone):** on a place or tattoo list, **Near me** sorts by distance and shows it ("350 m"). On the map it centres on you. Your position stays on the phone and is never sent anywhere.
- **Trip shortlist (phone):** pick a city chip in a places box. Places you want to go to come first, each with **Open in Maps**.
- **Export for Google My Maps (PC):** on a places box, the button under **Box settings and export** downloads a KML file with names, notes and pins (only the city you picked, if you picked one). Import it at mymaps.google.com, or send it to a friend.

## Films, books and tidy names

- **Films and series** are looked up on Wikidata, **books** on Open Library (both free, no account). When there's one clear match (same title, and same year if the card has one), the empty year, director or writer, and kind are filled in, and the title shows ✓ confirmed. When several films share the title, Needs a look asks "Which one is it?" with up to three to pick from. No match leaves the card as it is, and a field you typed is never changed. This runs after "Understand all" has read everything, and the **Look it up** button on a film or book does it at once.
- **Same film or book twice** shows on the Duplicates page.
- **A film you didn't save on Instagram** goes in `my_films.json`. It joins your films box as "to watch" at the next start, once. After that, change it in the app. The format is at the top of `sorter/my_films.py`.
- **Where to watch:** filled from TMDB only if you've added your free key in Settings (see "Safety net").
- **Tidy names:** Needs a look has a section like "City: Milan (31), Milano (12), milan (2)", with **Use "Milan" for all** and **Not the same**. It covers cities, countries and tags. Using one rewrites the cards in one go (undo it under Changes), and posts read later get that spelling too. Spellings count as the same when they differ only by case or accents, are a letter or two apart, or, for cities, are the same place on the map (Gdańsk and Danzica).

## Food and recipes

Posts read as recipes go into the box **Food and recipes** by themselves (it is made once at start; see
`box_setup.json`). Each recipe keeps: title, type (course), cuisine, diet, main ingredients, total minutes, time,
servings, ingredients, steps and its link. Values the AI inferred are marked "(estimated)"; gaps say "not stated".

Every recipe is also written as its own `.md` file in `%LOCALAPPDATA%\instagram-sorter\recipes` (change the
folder in Settings, "Recipes"; any synced folder works). Files follow every read and edit, and go away when a post
stops being a recipe. Each recipe has a fixed ID such as `R-012`. Posts in a hidden or Leave alone box are never
written out. `py -m sorter recipes` rewrites them all now.

### Recipes Google Doc

One Google Doc called "Recipes" holds an index (one line per recipe: ID, type, cuisine, diet, minutes, main
ingredients, status) and then every recipe. The sorter rewrites it about 30 seconds after a recipe changes, while
the app runs. Share it (Viewer is enough); a Claude project that adds it to its Files stays in sync.
Edits made in the Doc itself are replaced: change a recipe on the sorter's post page.

Set it up once (about 10 minutes, free):

1. Go to console.cloud.google.com and make a project, for example "sorter recipes".
2. APIs and Services, Library: turn on **Google Docs API**.
3. Google Auth Platform: fill in Branding (app name, your Gmail), Audience "External", and add your Gmail as a
   test user. Then press **Publish app** if you can: in Testing, Google ends the sign-in after 7 days.
4. Clients, Create client, type **Desktop app**. Download the JSON and save it as
   `%LOCALAPPDATA%\instagram-sorter\google_client.json`. Never put it in this folder or paste it anywhere.
5. In `~\Documents\sorter`: `py -m pip install -e ".[gdocs]"`, then `py -m sorter recipes-doc setup`.
   Sign in in the browser. Google may warn that the app is unverified: it is yours, so continue.
   The sorter may only touch files it made itself (scope `drive.file`).

The sign-in is kept in `%LOCALAPPDATA%\instagram-sorter\google_token.json`. `py -m sorter recipes-doc push`
updates the Doc now. If Settings says the sign-in has run out, run `py -m sorter recipes-doc setup` again.

## Using your saves

- **Three from your saves:** the phone home page (and the large widget) shows three things still to do each day, leaning towards older saves. Publishing includes two weeks of picks, so they change daily between publishes.
- **Weekly digest:** after a weekly check, both home pages say what came in ("12 new saves: 5 places, 3 films and tv, 2 you had already saved").
- **Still want it?** (PC, at the bottom of the side list): ten saves at a time that are over two years old and untouched. **Keep** or **Let go**. Let go hides a post from your boxes and the phone; nothing is deleted. Search with "Only ones I let go" to find it, and **Bring it back** on its page. A post page also has a **Let go** button.
- **Saved again and again:** merged posts show "saved 4 times". **Stats** (at the bottom of the side list) shows saves per week, the accounts you save most, and the boxes growing fastest.
- **Pick for me** (phone): on To watch, To read and every box, it opens a random one.
- **Ask in words** (PC search): "cafés in Copenhagen good for working". One small Claude call turns the question into filters and search words, costing a fraction of a cent.
- **This is wrong, read again:** on a read post, add an optional hint ("it's the bar, not the hotel") and it reads the post again. Guessed fields may be replaced; fields you typed never are.
- **Spot check** (at the bottom of the side list): 20 random AI-filled cards for Right or Wrong, with a running score per type ("Places 46 of 50 right").

## Sort the pile

**To sort** groups the pile for you: posts Claude would put in the same box sit together ("Put in Altri posti > Milanazione (37)"), then new boxes it proposed (names like "Recipes" and "recipe" count as one), then posts by what they were read as, then posts not read yet. Each group shows a few pictures; **File 37** puts them all in that box, **Check 12 at a time** goes through them in pages, **Show all** lets you click out the ones that don't belong first, and **Make the box and file** creates a proposed box.

- **Queue, then Apply:** a press on the To sort page (File, Ignore, make a box, Same as this box, Undo) only queues it: the group turns green with "✓ Queued". Press as many as you like, then **Apply** at the top does them all at once and the page reloads once. **Take back** removes one that is waiting. The queue survives leaving the page. Only the posts you saw when you pressed are filed, and each change gets its own line on Recent changes. Sort, One at a time and an opened group use the same queue: the next posts come up without a reload, and Z takes back the last press.
- **On its own:** after reading a post, the app files it by itself when Claude named a box you already have, the box is the right type, the box isn't left alone and nothing about the post needs a look. The switch is on the To sort page. The "Filed by itself" group lists what it did, with Undo for one post or the whole day. A post you take back out is never filed again by itself.
- **One by one:** on a To sort post, press 1 to 9 for the box choices, S to skip, Z to undo the last thing you did.
- **Move to…:** on every card in a box or in search, and next to each box on a post's page. Press it (or point at the card and press **M**), type a few letters of the box, press Enter. The post moves at once, the page stays where it was, and the bar at the bottom has **Undo** (also Ctrl+Z). The boxes you used last come first. Moving from a box also takes the post out of the boxes inside it. Leave alone and hidden boxes are never offered, and posts that are only in one of them have no Move button.
- **Ticking several:** tick posts in a box or in search and use the bar at the bottom to move, tag or take them out. Shift+click ticks a whole row of posts; **Tick all shown** ticks everything the box shows.
- **Finding one inside a box:** press **/** and type: only matching cards stay.
- **Going through a box:** open a post from a box, a search or a list and use **Previous** and **Next** (or the arrow keys), then **Back to** the same place in the list.
- **Reading** shows in the top bar of every page while it runs, and says when it has finished.
- **Changes:** every bulk action is listed under Changes with an Undo button, and a backup is made before each undo.

Taking a post out of a box that came from Instagram only hides it here: nothing is written to Instagram, and the next import won't put it back.

## Safety net
**Backups.** A copy of your library goes to the `backups` folder next to it before every import, every weekly
check and every upgrade of the sorter, and once a day while posts are being read. The newest 7 are kept, plus one
per month. On Settings you can make one now, and name a second folder (a OneDrive folder, say) that gets a copy of
each. Thumbnails are not backed up: they come back when a post is read again.
- `py -m sorter backup` makes one now.
- `py -m sorter restore --list` shows them; close the sorter, then `py -m sorter restore <name>` puts one back.
  The library as it was a moment before is kept as a backup too, so a restore can be undone.

**Status line.** The home page says in one sentence each whether the Instagram login, Claude, the weekly
check, the phone publish and the last backup are fine (green, at the bottom) or need you (red, at the top), and how long reading has left.
The Claude credits used this month and a rough cost are shown at the bottom; set the prices on Settings.

**Posts no longer on Instagram.** Instagram gives the same empty answer for deleted and private posts, so the
sorter asks twice, a week apart (the second try comes with the weekly check). Then the post is marked "No longer
on Instagram": the card stays, it isn't tried again automatically or counted as failed, and its page has a button
to try again. They are listed under "No longer on Instagram" on the home page.

**Desktop icon.** `py -m sorter shortcut` makes an icon that starts the sorter and opens it in your browser
(it just opens it if the sorter is already running). It asks whether to also start the sorter when Windows starts.

**Update button.** On Settings, **Update and restart** gets the newest version (`git pull`), installs anything new
it needs, and restarts the sorter in a new window. The post being read is finished first, and reading carries on
after the restart. If the folder has hand edits, or anything fails, nothing is changed and it says why.

**An older sorter still open.** After `git pull`, `py -m sorter` checks what holds 127.0.0.1:8765. If it is a sorter
running older code (for example the window Update and restart opened), it asks it to close, waits for the post being
read and any phone upload to finish, then starts the new version. A sorter from before this check is stopped by its
process number, only after checking it answers like the sorter and is a Python program. Any other program on the port
is never touched. If the same version is already running, nothing restarts. `py -m sorter publish` warns when an
older sorter is still open, because its automatic publish can send the old phone files again.

**Where to watch (optional).** To look up where films and series stream, get a free TMDB key
(themoviedb.org → Settings → API → "API Key", v3) and paste it on the sorter's **Settings** page under
"Where to watch", with your country (IT by default). Or set the `TMDB_API_KEY` environment variable. The key
stays on your PC. With a key, "Where to watch" is filled after each reading run (see "Films, books and tidy names").

## Tests
```
py -m pip install -e ".[dev]"
py -m pytest
```

## Your phone dashboard
The PC builds a read-only copy of your boxes and uploads it to Cloudflare Pages (free). Cloudflare Access (free for one person) asks for a code sent to your email before anyone sees it. Set it up once:

1. Install [Node.js LTS](https://nodejs.org) on the PC.
2. Make a free [Cloudflare account](https://dash.cloudflare.com/sign-up), then in a terminal in this folder:
   ```
   npx wrangler@4 login
   npx wrangler@4 pages project create my-saves --production-branch main
   ```
   Pick your own project name (lowercase letters, digits and dashes). Your page will be `https://<name>.pages.dev`.
3. **Lock it before anything goes up.** In the Cloudflare dashboard open **Workers & Pages** → your project → **Settings** → **General** → **Access policy** → **Enable**. This locks every deployment address (`*.<name>.pages.dev`). Then open **Zero Trust** (choose the Free plan if asked) → **Access** → **Applications**, edit the application Cloudflare just made for the project, and:
   - add a second public hostname, the bare `<name>.pages.dev`, so the main address is locked too;
   - set the policy to action **Allow**, include **Emails** = your email;
   - keep **One-time PIN** as the login method and set the session duration to 1 month. Save.
4. Check it in a **private Safari tab**: `https://<name>.pages.dev` and `https://test.<name>.pages.dev` must both ask for your email and a code. If either shows anything else, stop and fix step 3. After your first publish, also open the deployment address the result page or terminal prints (`https://<letters>.<name>.pages.dev`): it must ask for the code too.
5. Create `publish.json` in your library folder (`%LOCALAPPDATA%\instagram-sorter\`), or add the key if it exists:
   ```
   {"cloudflare_project": "my-saves"}
   ```
6. Press **Publish to phone** on the home page (or run `py -m sorter publish`). After that the sorter also publishes by itself whenever a background run has read all posts.
7. On the iPhone, open the page in Safari, log in with the code, then Share → **Add to Home Screen**. If the code login keeps failing inside the Home Screen app, use the page in Safari instead.

Untick **Show on phone dashboard** on any box you want to keep off the phone (boxes you **Leave alone** still go up unless you untick this too). What goes up for each post: its title, summary, card fields (including coordinates), notes, tags, the author's handle, the transcript and on-screen text the AI read, the save date, dates of events, and a small thumbnail. No videos, no Instagram media links, and nothing from boxes you keep off the phone.

For the scrapbook it also sends the days and times, your stickers, lines and cuts, and one sharper photo (at most 1080 pixels wide) for each save that is in it.

## Your scrapbook

A paper notebook on the phone dashboard, one page per day, of the saves you really used. Open it from the phone's Home.

- **Getting in.** A save enters by itself when you tap a done status on the phone or the PC: been, loved, watched, read, played, listened, cooked, made it, bought, done (tattoos). Anything else, such as a wish or some art, goes in with **Tape it in** on its card. Saves you marked done before this feature don't enter by themselves, because their day isn't known.
- **On a page.** Tap a scrap to add a sticker or one line, change its day, cut its photo, or take it out. Swipe or tap the date at the bottom to turn the page.
- **Cutting.** *Stamp* cuts up to three details of the photo with a stamp-shaped cutter. *Rough cut* follows the line you draw with your finger.
- **Sharp photos.** New reads keep a larger copy of the photo. When you cut an older save, the PC opens that one post again without your login (3 or 4 requests, at the usual slow pace, once per save). If Instagram refuses, the usual 24-hour stop starts. If the post shows another picture now, the small photo stays.
- **From phone to PC.** Your changes show on the phone at once. The PC looks for them about every half hour, when at least 2 hours have passed since the last publish, and then publishes.
- **Leave alone** and hidden boxes never take part, even when the save is in another box too.

The app never writes a line or picks a sticker, and Claude is not used here. The typefaces are Mansalva (SIL Open Font License) and Special Elite (Apache License 2.0); their licences are in `sorter/dashboard/fonts`.

## Taps from your phone

A few things work from the phone dashboard too:

- On a card: set its status (for example "been"), tap **Still want it** or **Let go**, or tap **This is wrong** with a short note.
- On **Needs a look** (link on the home screen): tap **It's right** or **Ignore**.

Each tap shows "waiting for your PC" until the PC takes it in. Without signal, the phone keeps the tap and sends it later.
The PC collects taps each time it publishes (so also after the weekly check), before it builds the new copy.
"This is wrong" adds the card to Needs a look on the PC. If you changed the same thing on the PC after the tap, the PC wins.

How it works: the dashboard has one small Cloudflare function (`_worker.js`, behind the same Access lock).
It keeps taps in a free Cloudflare KV store named `<your project>-taps` (for example `my-saves-taps`), bound to the
Pages project as `TAPS`. Taps expire after 30 days if never collected. The PC uses the wrangler sign-in it already
has for publishing, so there is no extra key. If the store doesn't exist, taps stay on the phone and publishing works as before.

One-time setup (already done for my-saves; only needed for a new project):

```
npx.cmd wrangler@4 kv namespace create my-saves-taps
```

Then in the Cloudflare dashboard: Workers & Pages > my-saves > Settings > Bindings > Add > KV namespace,
variable name `TAPS`, namespace `my-saves-taps`, for Production. Publish once more after adding it.

## Home Screen widget and box views (iPhone)
The widget shows photo tiles for three of your boxes (Media, Places and Food unless you change them). Tap a tile and that box opens inside the free **Scriptable** app, with no login: the script downloads the box with a Cloudflare service token kept on your phone. Each box shows the view that suits it: a to-watch / to-read list for Media (filter Movies, TV series, Books), a map for Places, a picture grid for the rest. **Keep**, **Done** and **Bin** go back to your PC; it takes them in before the next Publish. Hidden and Leave alone boxes never go to the phone.

1. In Cloudflare **Zero Trust** → **Access** → **Service credentials** → **Service Tokens**, create a token called "saves widget" (duration: 1 year or non-expiring). Copy the **Client ID** and **Client Secret**; the secret is shown only once.
2. Open the dashboard's Access application → **Policies** → add a policy with action **Service Auth** that includes that service token. Keep your email policy as it is.
3. Check it's still locked: on the PC, `curl.exe -I https://<name>.pages.dev/data/phone/index.json` must answer with a redirect to the Cloudflare login, not the data.
4. Install **Scriptable** from the App Store. Make a new script named **Saves** and paste the contents of `widget/saves.js` (if you had the old `saves-widget.js` in a script called Saves, replace its text; the address and token stay).
5. Run it once in Scriptable and paste the dashboard address and the two token values. They stay in Scriptable's Keychain on your phone. Run it again any time and choose **Change address or token** to fix a typo or a new token.
6. Long-press the Home Screen → **+** → **Scriptable** → pick the **medium** size, then tap the widget and choose the **Saves** script.

To pick other boxes for the tiles, add `"phone_widget": ["places", "food", "media"]` to `publish.json` in the app's data folder. Box groups: `media`, `places`, `food`, `workouts`, `shopping`, `tattoo`, `furniture`. A box with nothing in it gets no tile.

The widget refreshes about every 30 minutes. A box opens offline after it has opened once; taps made offline are sent the next time you open a box. The old dashboard in Safari still works behind the email code.

**To sort on the phone.** Each Publish also sends up to 50 To sort posts where the AI already named a box. Run **Saves** in Scriptable and choose **Sort To sort (50)**. One card at a time: tap **Yes → box** or swipe right to file it in the AI's box, tap one of the box chips for another box, **Skip** (or swipe left) to see it later, **Ignore** to take it out of To sort without a box. **Undo** takes back the last answer while you are still on the deck. Your PC applies the answers at its next Publish (one Recent changes entry per box, so you can undo them there), then sends the next 50. Leave alone and hidden boxes are never offered.
