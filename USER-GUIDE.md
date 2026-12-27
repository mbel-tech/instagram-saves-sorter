# Instagram sorter: user guide

The sorter takes the posts you saved on Instagram and puts them in boxes you can browse, search and tick off.
It runs on your own computer. It never posts, likes or changes anything on Instagram.

To install it, see [WINDOWS-SETUP.md](WINDOWS-SETUP.md) or [MAC-SETUP.md](MAC-SETUP.md).

## Start and stop

- **Start:** double-click **Instagram sorter** on your Desktop. Your browser opens http://127.0.0.1:8765.
- **Stop:** close the sorter's window, or press Ctrl+C in it.
- The page only works while the sorter runs. Your library stays saved when you stop it.

## The pages

| Page | What it is for |
|---|---|
| **Home** | How far the reading is, what needs you (red lines), your boxes, and Understand all / Stop. |
| **To sort** | Saves that are in no box yet, grouped by the box the AI suggests. |
| **A box** | Its posts as cards. Filters, a map for places, a to-watch list for films. |
| **A post** | Its card: what the AI read, the fields (address, ingredients, title...), notes, tags, status. |
| **Duplicates** | Posts that look like the same place, product or title. You choose what to merge. |
| **Side list, at the bottom** | Recent changes, "Still want it?" for old saves, Spot check, and Stats (saves per week, most saved accounts). |
| **Settings** | Import an export, the weekly check, backups, Update and restart. |

## Everyday things

**Instagram login is off at first.** The sorter then reads only the captions in your export. Turn it on in Settings,
**Instagram login**, for downloads and the weekly check.

**Get new saves in.** Either turn on the weekly check (Settings), or press **Check for new saves now**. For a
big catch-up, ask Instagram for a new export and drop the zip on Settings → Import. Importing twice is safe.

**Let the AI read.** Reading starts by itself after an import. Leave the sorter running. It reads captions first,
then downloads the rest one by one, slowly. It costs about $1 per 1,000 posts from your own Claude credits.

**Sort the pile.** Open **To sort**. Each group says where the AI would put its posts:
- **File 37** puts the whole group in that box. The group turns green with "✓ Queued" and waits until you press **Apply** at the top, so you can press
  several groups first. **Take back** removes one that is waiting.
- **Show all** lets you click out the ones that don't belong first.
- **Make it and file** creates a box the AI proposed.
- On one post: press 1 to 9 for the box choices, S to skip, Z to undo.

**Move a post to another box.** Press **Move to…** on its card (or point at the card and press M), type a few letters
of the box, press Enter. **Undo** is in the bar at the bottom. For several posts: tick them first (Shift+click ticks a
whole row), then press M.

**Fix a wrong card.** Open the post and type the right value. What you type is never overwritten. Or press
**This is wrong, read again** with a short hint ("it's the bar, not the hotel").

**Find something.** Use the search box at the top. Plain words work ("ramen"), and so does a question
("cafés in Copenhagen good for working").

**Mark what you've done.** On a card, set its status (for example "been" or "watched"). Filters on each box use it.

**Undo.** Every bulk action is listed under **Changes**, with an **Undo** button.

## Keep private boxes private

On a box's page, open **Box settings and export**:
- **Leave alone:** the AI never reads, tags or checks the posts in it. Use it for inspiration boards.
- **Hide:** the same, and the box stays off the phone page and out of the lists.
- **Show on phone dashboard:** untick it to keep a box off the phone.

## Phone (if you set it up)

- **Publish to phone** on the home page uploads a fresh copy. It also happens by itself after reading.
- On the phone, the page and the Scriptable widget show your boxes, maps and "Coming up" dates.
- Taps on the phone (status, Keep, Done) reach the computer at its next publish, or when it looks for them, about every half hour.
- **Scrapbook** on the phone keeps a paper page per day of the saves you really used. A save enters when you tap a done status such as been, cooked or watched, or when you tap **Tape it in** on its card. Tap a scrap to add a sticker or a line, or to cut its photo.

## When something goes wrong

- **A red "Needs you" box on the home page** says what is wrong and what to do, in one sentence.
- **"Paused"** means Instagram pushed back. Open instagram.com in your browser, clear any check, wait a day,
  then press **Resume**. This protects your account.
- **Backups** are made by themselves. To go back: close the sorter, then run `py -m sorter restore --list`
  and `py -m sorter restore <name>`.
- **Update:** Settings → **Update and restart**.

Every feature in detail: [README.md](README.md).
