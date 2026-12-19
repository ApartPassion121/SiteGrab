# SiteGrab

A free website downloader for macOS. It saves a whole site to your Mac so
you can read it later. It is a free alternative to SiteSucker.

- No account.
- No cloud. Files stay on your Mac.
- No extra Python packages. Only the standard library.

## Requirements

macOS with Python 3.9 or newer. Recent versions of macOS do not include
Python. If `python3 --version` fails, install Apple's developer tools:

```sh
xcode-select --install
```

Or install Python from [python.org](https://www.python.org/downloads/).

To install the `sitegrab` command in your Python environment:

```sh
python3 -m pip install .
```

## Start the app

1. Double-click **SiteGrab.app**.
2. One window opens with the SiteGrab page inside it. It opens no
   Terminal window and no browser tab.
3. Type a website address and press **Find pages**. SiteGrab shows the
   pages it finds, then you choose what to save. Pages render in Chrome
   by default under **More download options**. Clear the Chrome tick to
   save without Chrome. Under **More download options**, **Pages** has the
   depth, maximum pages and page filters, **Content** has external files,
   Chrome rendering and scrolling, and **Advanced** has request speed,
   cookies and the user agent.

The window has **Start** and **Stop** buttons in its toolbar. **Stop**
stops the local SiteGrab service. This stops a running download, the open
saved-site servers, and Custom code. **Start** starts the service again.
To quit, press Command-Q, or choose **SiteGrab** > **Quit SiteGrab**. Quit
also stops the service. The **Quit SiteGrab** button at the bottom of the
page asks to quit the app too. To search saved pages, choose **Edit** >
**Search Saved Pages…** or press Command-Shift-F. SiteGrab opens
**Saved sites** and puts the cursor in the search box.

SiteGrab needs Python 3.9 or newer. The app looks for Python in the usual
places: Homebrew, python.org, Apple's developer tools, and `/usr/bin`. If
it cannot find Python, the window shows a link to python.org. To use a
specific Python, set `SITEGRAB_PYTHON` to its path in the environment
before you start the app. The app carries its own copy of the SiteGrab
files and templates.

The **Open site** button opens a saved copy in your default browser with
saved local files by default. That needs a small local web server on this
Mac, which stops when you quit SiteGrab or press **Stop**.

If macOS blocks the app the first time, open **System Settings** >
**Privacy & Security** and choose **Open Anyway** for SiteGrab. On older
macOS versions, right-click **SiteGrab.app** and choose **Open**. This
build has no Apple developer signature, so macOS asks you to confirm it.

You can still double-click **Launch SiteGrab.command** to open the page
in a browser tab, or run `./bin/sitegrab --gui` from Terminal.

To build the app again from its source, run `./macapp/build.sh`. It needs
the Xcode command line tools and makes an app for Apple and Intel Macs.
To build the app and `sitegrab.zip` together, then check that every
bundled copy matches the source, run:

```sh
python3 macapp/release.py
```

The release script stops with an error if a bundled file is missing,
extra, or different from its source. To check existing files without
building them again, run `python3 macapp/release.py --check`. Publish
only files that pass this check.

From Terminal:

```sh
./bin/sitegrab https://example.com
./bin/sitegrab --gui
```

To run `sitegrab` from any folder, add `bin` to your PATH:

```sh
echo 'export PATH="$PATH:'"$PWD"'/bin"' >> ~/.zshrc
```

### Pick pages before download

In the app, **Find pages** first finds pages from links and sitemaps. It
reads the start page, each sitemap page, and pages linked from them up
to the **Page depth** limit, plus sitemaps. It shows the pages on the
**Choose what to save** screen in groups (sections). This step saves no
files and does not start Chrome. If the Chrome tick is on but Chrome is
not available, the log says **Chrome is unavailable; the download will
use basic mode.** The next download uses basic mode until Chrome is
installed.

- Every page starts checked. Clear a page or a section checkbox to leave
  it out. Use the **All pages** checkbox, or **Clear selection**, for the
  whole list. Type in **Search pages...** to filter a long list.
- The screen shows the selected count, such as **24 of 30 selected**, and
  an estimated page count. Images and styles used by selected pages are
  included. Your selection stays visible until you press **Download N
  pages** or **Back**.
- Press **Download N pages** to save only the checked pages and the files
  they use (styles, scripts, images and fonts). Links to unchecked pages
  stay online.
- Discovery checks up to 200 pages for links and shows up to 2000 pages.
  **Maximum pages** sets how many pages discovery checks for links and
  the normal download limit. **Page depth**, **Only follow links that
  match**, **Skip links that match**, robots.txt and **Read sitemaps** set
  the limits and filters for the list.
- Press **Stop** during discovery to keep the pages found so far. Press
  **Back** to close the list and change the address or options.
- From Terminal, `sitegrab` still downloads without the page picker.

### Pause, resume and queue downloads

The download has its own progress card. **Current stage** shows **Finding
pages**, **Downloading** or **Preparing the copy**. The card shows pages
and files saved, elapsed time, current activity and **Pause**, **Resume**
and **Stop** buttons. Technical messages are in the collapsed **Details**
section.

- Press **Pause** during a download. SiteGrab stops it and keeps the files
  already saved. Press **Resume** to continue from the same place. The
  next run checks saved files and saves only what is missing or changed.
- Press **Add to queue** to line up more addresses. Each queued address
  uses the options in the form when you add it and starts a full download.
  Queued addresses start one by one after the current download finishes or
  stops.
- While a download is paused, the queue waits. Press **Resume** to continue
  the paused download, or **Stop** to drop it and start the next queued
  address.
- The queue and a paused download are kept in a hidden file in the save
  folder. If you close the app, they are still there when you open it
  again. Press **Start queue** to start waiting addresses after you open
  the app.
- Each queued address shows its queue position, such as **Position 1 of
  3**. **Remove** takes one address out of the queue before it starts.
  **Clear queue** removes all waiting addresses. These actions do not
  delete saved files.

## What it saves

- HTML pages, styles, scripts, images, fonts, video and PDF files.
- Requests look like a normal desktop Chrome browser: a Chrome User-Agent,
  a browser `Accept` header, `Accept-Language` and a same-site `Referer`.
  Use `--user-agent` to send another name. This helps sites that refuse
  other clients. A JavaScript challenge or a sign-in can still block a
  download.
- Script and style files are read by a small parser that follows the
  JavaScript and CSS grammar, not by pattern matching. In JavaScript it
  reads string literals, static template literals, `import`, `import()`,
  `from` and `require()`. In CSS it reads `url()`, `@import`,
  `image-set()` and `src()`. It skips comments, JavaScript
  regular-expression literals and plain CSS strings, so `.logo.js` in a
  comment or pattern is not fetched. A template with `${...}` is not
  guessed. A value must start with `/`, `./`, `../`, `//` or `http`. A bare
  data, image, font, media or style file with a known extension is used
  too; a bare script file such as `logo.js` is not. A bare folder string is
  only a base for other files, never a page. Bare names are also tried
  inside the known asset folders.
  Import maps, module imports and paths to models, textures, data, fonts and
  media are saved. This helps animation and 3D pages that load more files
  with JavaScript. No extra tool is needed.
- Absolute links to static folders (`assets`, `static`, `media` and similar)
  and to files inside inline and external scripts are made local. Asset
  paths are also tried against those folders, and Draco 3D decoder files are
  saved when a page asks for them.
- CSS `url(...)` values in custom properties use a site-root path, because
  the style that uses them can be in another file.
- Links in pages and CSS change to relative local paths, so links point to
  the saved copy in the folder.
- When the crawl ends, one last pass reads every saved page, style, script
  and data file. A full web address of this site changes to a local link
  when that page or file is in the folder. This makes links that a script
  builds, and links to a page that was saved late, go to the saved copy.
  The pass also runs when the folder is already saved, so an older copy can
  be repaired. A file that is not UTF-8 text is left unchanged.
- A link that is not downloaded (another site, a page past the depth limit,
  or a link blocked by robots.txt) stays a full web address. It still works
  when you are online.
- CSS `url(...)`, CSS `@import`, `srcset`, inline `style=` and `<base>` tags
  are all handled. A style chain has no fixed round limit: a stylesheet can
  import another stylesheet as deep as the site needs.
- Lazy media is saved too: video posters (`data-poster`), frames with
  `data-src`, and backgrounds set with `data-bg` and similar attributes.
- In the app, each page opens in headless Chrome first (one tick under
  the address, on by default; clear it to save without Chrome). In
  Terminal, add `--render-js`. SiteGrab then saves the page as the browser
  shows it, and the pictures, styles, scripts, fonts and data files that
  it loaded. This finds text, pictures and data that scripts build at run
  time. See [Render pages in Chrome](#render-pages-in-chrome).
- A page that a script or a build manifest names with a full address is
  saved too, for example a data page that the script loads before it shows
  its text. SiteGrab saves these pages, and their pictures and styles,
  until the page limit (`--pages`) is reached. It does not follow links
  inside them, and it does not open sign-in, logout, delete, pay or other
  addresses that a download could act on.
- SiteGrab also reads build manifests, so a docs site that lists its pages
  in one file is saved in one pass. It looks for Next.js `_buildManifest.js`
  and `_ssgManifest.js`, Vite and VitePress `.vite/manifest.json` and
  `hashmap.json`, Docusaurus `routes.js` and `search-index.json`, and a JSON
  `sitemap.json`. The manifest routes join the same page queue, so
  `--pages`, `--include`, `--exclude`, robots.txt and the stop checks all
  apply. Dynamic routes such as `/blog/[slug]` are skipped because their
  real address is not known.
- At depth 1 and above, SiteGrab reads `/sitemap.xml`,
  `/sitemap-index.xml` (used by Astro) and the `Sitemap:` lines in
  `robots.txt`. Pages that no link names join the crawl, and the crawl
  follows their links too. Sitemap indexes, XML namespaces and `.gz` files
  work. Pages that `robots.txt` blocks are skipped. `--include` and
  `--exclude` also apply, and the page limit still applies. Use
  `--no-sitemap` to turn this off. Depth 0 does not read the sitemap,
  because depth 0 means one page.
- These script and manifest pages are saved at every depth, also at depth
  0, because the start page may need them to show its text.
- Pages are saved as UTF-8, so accented letters look right.
- The folder keeps the structure of the site, for example
  `example.com/blog/post.html`.

Default folder: `~/Downloads/SiteGrab/<site name>/`.

## End report

When a run ends, SiteGrab shows a short report. It says how many files were
saved (and how many of them are pages), and how many links were skipped
and why. For example:

```
Saved 12 files, including 4 pages (1.2 MB)
Skipped 2: 1 blocked by robots.txt; 1 blocked by a browser check.
```

The app shows the same words in its result line. A skip reason can be
`blocked by robots.txt`, `blocked by a browser check`, `past the page
limit`, or `past the file limit`. Failed links are listed in their own
line. A run with no skips says `Skipped 0.`

## Compression

SiteGrab asks a server for gzip and deflate. It also asks for Brotli (`br`)
and Zstandard (`zstd`) when this Mac can unpack them:

- a Python module: `brotli`, `brotlicffi`, `zstandard`, `pyzstd`, or
  `compression.zstd` in Python 3.14 and newer, or
- the `brotli` or `zstd` command.

macOS does not include these tools. Homebrew does:
`brew install brotli zstd`. SiteGrab uses them when they are there, and it
needs no Python package.

If a server sends a compressed type that SiteGrab cannot unpack, the link
fails with a clear message. SiteGrab does not save a damaged file. It stops
while it unpacks a file that grows past `--max-file-mb`, so a small
compressed file cannot fill the memory. The run log shows the types that
SiteGrab asked for. The optional Chrome mode (`--render-js`) reads every
type that Chrome reads.

## Open a saved site

In the app, press **Open** on a saved site (or **Open** in the download
result). SiteGrab starts a small web server on this Mac at `127.0.0.1`
and opens the saved page there. This is needed because browsers block
JavaScript modules and `fetch()` on `file://` pages. The server stops
when you quit SiteGrab.

**Saved sites** is your library. Each card shows the site name, its
original address, size and last updated date. Use **Search saved pages**
to search every saved page in every saved site. Each result shows the
site, page title and a short excerpt with your words marked. Press a
result to open that page. Clear the search box to see the site cards
again. Sort the cards by **Last updated**, **Name** or **Size**. Use
**Rebuild index** to read all saved pages again after changing saved
files by hand. Each card has **Open**, **Settings**, **Update** and
**More**. **Show folder** and **Delete** are inside **More**. **Delete**
asks first and names the folder. It removes only that site's folder and
its files. It cannot be undone. It does not touch other folders.

If a saved local server uses that folder, SiteGrab shows it in the question
before you confirm. A running server stops before the folder is removed.
Its server file in `~/.sitegrab/servers` stays saved.

When a download ends, SiteGrab says **Download complete. Some features may
still need the original website.** It shows the saved files, the failed
and skipped links, and the possible live requests that the folder check
found. The folder check is a hint: it reads saved files only and cannot
find every request that a script builds while it runs.

If **Saved sites** cannot load, the card shows the error and a **Retry**
button. The page has a **Skip to main content** link, visible focus rings,
plain buttons and landmark regions for screen readers. The layout wraps
for narrow windows without hiding actions.

Press **Settings** on a saved site to open its dedicated settings screen:

- **Overview** shows the original address, saved folder, size, last update
  and start page.
- **Opening** lets you choose the start page, shows whether the local
  server or built-in viewer is running, and has **Open**, **Start** and
  **Stop** where they apply. A linked server profile and the Opening
  screen use the same start page.
- **Connection** offers **Use saved files** or **Fill missing files from
  the live site** and shows which one is selected.
- **Next update** keeps page depth, maximum pages, selected pages and
  Chrome rendering together. These settings are marked **Used for the next
  update.** Press **Update** in **Saved sites** to apply them. Leave
  Selected pages empty to check all pages again.
- **Advanced** holds the server template, port, custom code, cookies and
  logs. It shows the selected server configuration and **Save changes**.

If the site has no server yet, SiteGrab runs the folder check and shows a
likely setup. Press **Add server** to save it. **Open** then starts that
server profile and opens its address. If more than one server profile
uses the folder, Advanced shows a list. Choose one there before you
change the start page or connection, and before **Save changes** can edit
a profile for that folder. Open uses the profile you pick. If a site has
no server profile, **Open** uses the simple viewer.
Standalone profiles are under **App settings** > **Manage standalone
server profiles**.

Connection also appears in this settings screen. **Use saved files**
turns the relay off. **Fill missing files from the live site** turns the
relay on and needs internet. SiteGrab remembers this choice for that site,
separately from the server template. The site's server profile keeps its
saved live address and cookies file when the relay is off, but the local
server does not use them then. A running server restarts when the choice
changes. Use **Live relay** or **Relay + sign-in** under Advanced to set a
custom live address or cookies file. With the relay off, saved scripts can
still make their own network requests. SiteGrab does not block them. Do
not call a mode fully offline unless network access is blocked and tested.

From Terminal, serve a saved folder yourself:

```sh
./bin/sitegrab serve ~/Downloads/SiteGrab/example.com
```

This serves `http://localhost:8080/` by default. The server sends
`application/wasm` for Wasm files and the right JavaScript type for ES
modules. Use `--port 9000` for another port and `--open` to open the start
page in the browser. Add `--isolate` when a page needs `SharedArrayBuffer`
in threads: it sends cross-origin isolation headers, and it can block files
from other sites. The older `--serve PATH` option also works. Press
Control-C to stop. The top-level `--open` option does the same after a
download: it serves the site and opens it, and keeps running until you
press Control-C.

### Search inside a saved site

When SiteGrab saves a site, it also makes an index in the
`.sitegrab-search.json` file in that folder. The index has the title, a
short text copy and the different words of each saved HTML page. It skips
common words such as `the` and `and`, and it does not read words in
scripts, styles or elements marked hidden in the HTML. For text without
spaces, such as Chinese or Japanese, the list keeps pairs of characters.

Saved sites uses one search box for every saved site. Type one or more
words in **Search saved pages**. The start of a word also matches, so
`comp` finds `computer`. All words must be in the same page. Each result
shows the site, page title and a short excerpt around the matched words,
with the matched words marked. Press a result to open that exact page in
the viewer or linked server. The site list uses the same index, and
**Rebuild index** builds every site's index again. SiteGrab builds a
missing or older index on the first search.

When you open a saved site with **Open site** or `sitegrab serve`, each
page shows a search box at the bottom right. The viewer shows the saved
pages that have all of your words. Click a result to open that page.

Search uses only the index files in the saved folders. It runs on this Mac
and needs no internet connection.

- Search looks at saved HTML pages only. It does not search PDF files,
  images, sounds or other files. The list omits pages whose last update
  found them gone from the site.
- The index updates after each download. **Rebuild index** is for changes
  made outside SiteGrab, or to repair an index.
- A page keeps up to 1,000 different words. A very long page can miss
  some words after the first 1,000. To keep disk use bounded, a page
  keeps up to 12,000 characters of text and a site keeps up to 1,500,000
  characters of text. Each site's index file is capped at 32 MB. If an
  index would be larger, SiteGrab first leaves out some stored page text,
  then leaves out pages at the end of the sorted list. Library search
  shows at most 50 results at a time.
- The search box inside the viewer is part of the viewer. A page opened
  directly as a `file://` address has no search box. The viewer reply
  leaves out the stored page text; it sends only titles and words.
- To let the search box run, the viewer removes the page's own
  `Content-Security-Policy` meta tag from the reply. The saved file on
  disk does not change.
- An older saved site with no index shows a message in the viewer search
  box. Save the site again, or use **Rebuild index** in **Saved sites**,
  to make its index. SiteGrab also adds pages that were already saved and
  have no words yet.

### Fill missing files from the live site

Some saved pages ask their server for files or data that the crawl did not
keep. A live relay can ask the saved site for a missing file while you are
online, and keep the reply:

```sh
./bin/sitegrab serve ~/Downloads/SiteGrab/example.com --relay
```

In the app, press **Settings** on a saved site and look at **Connection**.
Choose **Use saved files** to turn the relay off, or **Fill missing files
from the live site (needs internet)** to turn it on. SiteGrab remembers
this choice for that site. The relay switch is not in **More download
options**. SiteGrab keeps these settings in the site's `.sitegrab` file
and keeps them when a new download updates the site. It also keeps the
start page choice and **Next update** settings there. If you move a saved
site folder and the old path is gone, SiteGrab links its saved server
profile to the new path. The server profile keeps its saved live address
and cookies file while the relay is off. The local server does not use
them when the relay is off.

- **Use saved files** turns the relay off. Saved scripts can still make
  their own network requests. SiteGrab does not block them. Do not call this
  mode fully offline unless network access is blocked and tested.

- The relay talks only to the saved site's own address, which SiteGrab
  writes in the `.sitegrab` file, or to the live address saved in its
  server profile. It does not fetch other sites.
- It uses GET and HEAD. It sends no form posts. It sends the saved cookies
  file only when the relay is on and only to the saved site's address.
- A small reply is kept when its type fits the file name. The next open can
  use it without the live site. Large or compressed replies are not kept.
- A service worker script can be fetched like any other file. The page's
  own backend still has to accept the relay's requests.
- This needs internet. It does not make a live service work without the
  live site. A game, a chat, a sign-in page or data from another service
  still needs its own server.

## Local servers

The **Advanced** section of a saved site's settings starts a server for
that saved site. **App settings** > **Manage standalone server profiles**
opens the same form for a folder that is not a saved site. By default the
form uses **Files**, which serves local files. Pick a folder and press
**Add server**; SiteGrab checks the folder when you pick or change it. You
can also press **Check this folder**. Nothing starts by itself.

Template, start file, port, live address, cookies, extra options and
custom code are under the **Server template, port and custom code**
section. The **Local servers, saved configurations and logs** section
shows each saved configuration and its log for **Game server** and
**Custom code**. The server list shows **Running on this Mac** or
**Stopped**. If you change the settings of a server that is running on
this Mac, stop it and start it again to use the new settings.

- The folder check is a hint. It reads only local files. It makes no
  network request and starts no server. It marks one template **Likely**
  and gives one plain reason. It reads saved files only and cannot find
  every request that a script builds while it runs.
  All templates stay in the list, so you can pick another one.
- The check also runs when you press **Start** for a Files or Live relay
  server. If the folder needs a live server, the app shows that sentence.
  The server still starts, because you chose it.
- When the site needs a backend, the check says in plain words: **This
  site needs a live server, a copy will not work.** It marks **Live site
  only**, which opens the real address. This happens for a WebSocket, a
  live form post, live data from the site or another host, a sign-in
  without saved files, or a folder with no page to serve.
- Each server is a plain text file in `~/.sitegrab/servers`. Open one in
  TextEdit. Each line is `key = value`; lines that start with `#` are
  notes. There is no JSON. The examples are in `sitegrab/templates`, and
  the picker reads its starting values from those files.
- The fields are `name`, `template`, `mode`, `folder`, `port`, `start`,
  `spa`, `read_only`, `cookies`, `target` and `command`. Port `0` picks any
  free port. A cookies file is used with **Relay + sign-in** and with
  **Save what I see now** on a **Live site only** profile.
- The templates are Files, Single-page app, Game files, Media files,
  Read-only forms, Live relay, Relay + clean URLs, Relay + sign-in, Live
  site only, Game server and Custom code.
- **Read-only forms** keeps the page and answers a form submit with a
  local "not sent" reply. **Live relay** asks the saved site's own address
  for missing GET files while you are online. **Relay + sign-in** sends a
  cookies file to that address only. A relay needs internet.
- **Game server** starts a program you already have, in its folder, with
  `{port}` replaced by the local port. Its output goes to a log file in
  `~/.sitegrab/servers/logs`. It only works as well as the program you
  install.
- **Custom code** runs one small Python file in a sandbox on a local
  port. To start, choose the **Custom code** template, choose a folder,
  and press **Write starter server.py**. It writes a small `server.py` in
  the folder that serves the files there. You can also write your own
  file: put it inside the folder and set `start` to its name, for example
  `server.py`. SiteGrab starts it with `python3 -I -S -B -u`. The file
  gets the port as its first argument and in `PORT` and `SITEGRAB_PORT`.
  `SITEGRAB_FOLDER` is its folder, and its working folder is the folder.
  It must serve `http://127.0.0.1:<port>/` itself. Its output goes to a
  log in `~/.sitegrab/servers/logs`. Each run gets a private temp folder
  in `TMPDIR`. SiteGrab removes that folder on **Stop**.
- Limits for Custom code: on macOS the file runs under `sandbox-exec`.
  The Python file must be plain UTF-8 text and 100 KB or smaller. It can
  read its folder and system files. Each run gets a private temp folder
  that it can write in; SiteGrab removes that folder on Stop. It cannot
  write files in its folder. On macOS it runs under a sandbox: it can
  write only its log and the temp folder, cannot start other programs,
  and can use the network only to listen on 127.0.0.1. On Linux it needs
  bwrap (bubblewrap): it gets a read-only folder view, but it can start
  other programs and use any network address. It gets 30 seconds of CPU
  time, 1 MB of log output and 128 open files. There is no memory cap.
  The code is yours; read it before you run it. It stops when you press
  **Stop**, or when you quit SiteGrab. A crash shows as stopped, and a
  fixed port that is already in use is refused before start. Other
  systems cannot start Custom code.
- Limits: a local server cannot take the place of a backend. A WebSocket,
  a form post, a payment, a sign-in that needs the server, or another host
  gets **Live site only**. Roblox and other online games still need their
  own servers. The check uses local files only; it does not try the live
  site.

### Read-only copies of live pages

When a folder check marks **Live site only**, the Local servers panel
offers **Save what I see now**. A **Live site only** server in the list
also has this button. It opens the live address in Chrome and saves the
page you see as a new folder named `<site>-readonly` in your downloads
folder.

- Add a file in the **Cookies file** field when the page needs a sign-in.
  Chrome uses the file. The cookies file is not copied into the saved
  folder.
- The copy holds one page and the files that page loaded (styles, images
  and fonts). It does not follow links to other pages. Chrome scrolls the
  page, so content that loads on scroll is included.
- The copy is marked **Read-only copy**. Links do not open. Forms and
  controls do not send or change data. Page scripts are removed. A yellow
  banner at the top says the copy is read-only.
- Press **Open copy** to read it, or open it later from **Recent
  downloads**. Files and Read-only forms servers also serve a read-only
  copy as read-only, and answer any form post with a local "not sent"
  reply.
- The copy is honest about what it is: live data shows the value at the
  time of saving, and forms show their state but do not work.

### AI fill (optional)

The **AI fill (optional)** box in the Local servers panel is off by
default. The form works fully without it.

- When it is on, AI fills only the fields of the template you selected:
  `name`, `port`, `start`, `spa`, `read_only`, `target` and a short note.
  It cannot change the template type, add a field or command, or skip a
  check.
- It uses an OpenAI-compatible `/chat/completions` address. You can use a
  local Ollama server (`http://127.0.0.1:11434/v1`) or a cloud service.
- A cloud key is kept in the macOS Keychain, or in `SITEGRAB_AI_KEY` (or
  `OPENAI_API_KEY` / `BASETEN_API_KEY`) in the environment. It is not
  written to the settings file or the log.
- The current form values (folder, template, mode, port, start, flags and
  live address) and your note go to the AI address you set. AI is not
  needed for any part of SiteGrab.

## Render pages in Chrome

Some pages build their text in the browser. With Chrome render on,
SiteGrab opens each page in headless Chrome, waits for it, and saves the
page as it looks. It also saves every file the browser loaded, so a path
that a script builds is found without guessing. SiteGrab uses the Google
Chrome already on your Mac, so it needs no extra package.

In the app, one tick under the address turns this on, and it is on by
default. Clear the tick to save without Chrome. A second tick under it,
**Scroll each page in Chrome**, scrolls each page before saving. It is
off by default. In Terminal, add `--render-js` to turn Chrome render on,
and add `--render-scroll` with it to scroll each page:

```sh
./bin/sitegrab https://example.com --render-js
./bin/sitegrab https://example.com/long-article --render-js --render-scroll
./bin/sitegrab https://example.com/member --render-js --cookies ~/site-cookies.json
```

- This mode is slow. Each page waits for its scripts and files.
- `--render-scroll` (or the scroll tick in the app) scrolls each page from
  top to bottom. After each step it waits for network activity to stop.
  This loads pictures, galleries and long article text that appear only
  after a scroll. It is slower, so it is off by default. It scrolls the
  page itself, not a separate scroll box inside the page.
- Scroll mode stops at the end of the page or at the render timeout. If the
  timeout is reached first, SiteGrab writes a warning in the log and saves
  the page with what loaded so far. A page that loads more with no end,
  such as some feeds, stops at `--render-timeout`. Increase it for long
  pages.
- The page scripts run. Use it only on sites you trust. SiteGrab answers
  form posts and other changes with an empty reply, so they do nothing.
  The site still sees a real browser visit.
- Google Chrome must be installed. If the app cannot find Chrome during
  discovery or at the start of a download, it logs
  **Chrome is unavailable; the download will use basic mode.** and saves
  with basic mode. After a download, the result and the log say
  **Mode used: Chrome render.** or **Mode used: Basic mode.** In Terminal,
  use `--browser PATH` for Chrome Beta, Chromium, Edge or Brave.
- `--cookies FILE` reads a JSON cookie list or a browser storage-state file
  (`{"cookies": [...], "origins": [...]}`). This opens member pages. Keep
  the file private: it holds sign-in data.
- Hash routes (`#/docs/page`) are visited too. Each rendered state is
  saved as its own clean HTML file, for example `docs/page.html`, and the
  hash links change to relative local files. Scripts are removed from
  these route pages, so their rendered text stays in the folder. Each
  route counts as a page, so `--pages` limits the number that are saved. A
  link stays a hash link when its route was not saved. A page that needs a
  click to show more text still needs that click, and a page that a script
  builds from HTML pieces can stay incomplete.

## When a site says 429

A 429 reply means "Too Many Requests". It can be two different things.

- A normal rate limit. SiteGrab reads the `Retry-After` value, waits, and
tries up to four times. If the file still fails, it stays pending for a
later run. After 25 such failures the run stops and says so.
- A browser check. Some sites, such as sites on Vercel, return a 429
challenge page. SiteGrab cannot pass that check with a normal request. It
skips the file, keeps the rest of the page, and reports how many files it
skipped. It does not try to bypass the check.

Use fewer parallel downloads and a pause if a site limits you:

```sh
./bin/sitegrab https://example.com -t 1 -w 1
```

The app has the same two fields in **Options**. Wait before you try again.
Do not run the crawl many times in a row.

## Run coding exercises locally

Some small coding sites post code to a server and show a table of test
results. SiteGrab can keep the form and the visible tests, then run the
same Java tests on this computer.

```sh
./bin/sitegrab https://codingbat.com/prob/p183394 --interactive
./bin/sitegrab serve ~/Downloads/SiteGrab/codingbat.com
```

The first command saves the page, its form and its sample tests in a
`.sitegrab-tests.json` file. It changes the form to use
`/_sitegrab/run?page=...`. The server adds a local token to that address,
so another web page cannot send code to it. Open the saved page at
`http://localhost:8080/` and use the form as usual.

- SiteGrab wraps the submitted Java method in a small class and a runner.
  It compiles with `javac` and runs the tests with `java`.
- It handles a normal POST form and a shared script that posts to `/run`
  or `/runx` (as the CodingBat editor does). Quote types and template
  literals are all matched. A shared script gets the local token too, and
  a request with only the problem id finds its saved tests.
- A form that uses GET is left unchanged. A GET form does not send code
  in the body, so it cannot use the local runner.
- The result table goes into the page's results area. A compiler error
  starts with the `line:` marker the page uses, and its `data-line` value
  names the same line.
- Starter code is read from a plain editor block, rendered ACE lines, or
  an `editor.setValue(...)` script. Line breaks are kept.
- A run that stops early with `System.exit` or a crash fails, even when
  the exit code is zero. The page says that the program exited early.
  A class whose constructor fails shows that error, not an early exit.
- Java 17 or newer is needed. The compiler is not a Python package.
- On macOS the runner uses `sandbox-exec`. On Linux it needs `bwrap`
  (bubblewrap) for a private network and file view. The Linux sandbox gets
  a clean environment with a private home and temp folder. Other systems
  return a clear message instead of running code.
- The runner has a short wall-clock timeout, a 64 MB Java memory cap and a
  temporary folder. It cannot use the network, read your home folder, or
  start other programs. Output is kept to a fixed limit.
- The submitted code cannot forge a passing result by printing the table
  format. Each test case gets a new private marker before the answer class
  loads, and the runner removes its own source and class files first.
- This is for small Java method exercises with a POST form and visible
  sample tests. It does not run other languages or every possible site.
- If Java or the sandbox is not available, the result page says so. The
  saved page still works.

## Command line

```
sitegrab serve PATH [--port N] [--open] [--isolate] [--relay]
sitegrab URL [options]

  -o, --out DIR        folder for saved sites (default ~/Downloads/SiteGrab)
  -d, --depth N        links to follow (default 5, 0 = start page and its
                       script or manifest pages)
  -p, --pages N        maximum number of pages (default 500)
  -t, --threads N      parallel downloads (default 8)
  -w, --wait SECS      pause between requests (default 0)
  -e, --external       also save images/styles/scripts from other sites
  -i, --include REGEX  only follow page links that match (repeatable)
  -x, --exclude REGEX  skip page links that match (repeatable)
      --max-files N    maximum number of files (default 5000)
      --timeout SECS   wait for a server (default 20)
      --user-agent STR name sent to web servers (default: Chrome on macOS)
      --render-js      open each page in headless Chrome first (slow)
      --render-timeout SECS  longest wait for one page (default: 30)
      --render-wait SECS     quiet time after a page loads (default: 1)
      --render-scroll  scroll each rendered page to load content that
                       appears on scroll (use with --render-js)
      --interactive    save Java exercise forms and visible tests for the
                       local test runner
      --cookies FILE   JSON cookies or storage state (with --render-js)
      --browser PATH   Chrome program to use with --render-js
      --overwrite      replace files that are already saved
      --ignore-robots  ignore robots.txt (also --no-robots; only with
                       permission from the site owner)
      --no-sitemap     do not read sitemaps for more pages
      --max-file-mb N  skip files larger than N MB (default 200)
      --zip            make a zip file after the download
      --open           serve and open the start page when finished
      --gui            open the local web interface
      --serve PATH     old form: serve a saved site on 127.0.0.1:8765
      --port N         web interface or old --serve port (default 8765)
      --no-browser     do not open the browser with --gui
  -q, --quiet          less output
```

With `--include`, the images, styles and scripts of every matching page are
still saved, so the saved copy has those files.

Examples:

```sh
# One page and its images and styles
sitegrab https://example.com -d 0

# A whole documentation site, only the /docs/ part
sitegrab https://example.com/docs/ -d 6 -i '/docs/' -w 0.2

# A small site, also with off-site images, as a zip file
sitegrab https://example.com -e --zip

# Open a saved site with a local server (modules and fetch work)
sitegrab serve ~/Downloads/SiteGrab/example.com
```

## Resume and updates

Each saved site has a `manifest.json` file in its folder. It lists each
address, its local file, its status, and the server's `ETag` and
`Last-Modified` values.

- A stopped download leaves some files `pending`. The next run saves those
  files too.
- A later run checks the known files first. It sends `If-None-Match` and
  `If-Modified-Since`. A `304 Not Modified` reply keeps the saved file. A
  `200 OK` reply saves the new copy.
- `--overwrite` does not send these headers. It downloads new copies of the
  pages it reaches.
- A server that sends no `ETag` or `Last-Modified` value gets a normal
  request, so that file is downloaded again.
- A page or file that failed for good (for example a 404 reply) is not
  tried again. A later run says that the link is still missing. Use
  `--overwrite` to try it again.
- A network error is tried again on the next run. Sitemap addresses are
  read again on every run.
- A folder from an older SiteGrab has no manifest. It is downloaded once
  more, then the manifest is made.

## Change reports and snapshots

The app keeps a small text history for each saved site, so an update can
tell you what changed instead of only saying that files were replaced.

- After a download or **Update** finishes, SiteGrab saves a compressed
  text-only snapshot in the hidden `.sitegrab-snapshots` folder inside the
  site folder. It holds the title and text of each saved page, and skips
  scripts, styles and elements marked hidden in the HTML. It does not keep
  pictures or page markup. Text that only a style sheet hides can still be
  in a snapshot.
- The next update compares the new snapshot with the one before it. The
  report lists pages added, removed and changed. For a changed page it
  shows the old and new words side by side.
- The **Change report** card appears in **Saved sites** and in the site's
  settings. It shows the latest result. Choose any two saved dates and
  press **Open report**. The browser app opens the report in a new tab.
  The Mac app opens it in a sheet with a **Done** button.
- Snapshots are on by default and limited. SiteGrab keeps the newest 5
  snapshots for a site, up to 16 MB in total. Older snapshots are removed
  when a new one passes the limit. Page text is capped per page and per
  snapshot so a very large site cannot use too much space.
- Clear **Keep text snapshots** in the report card to stop new snapshots
  for a site. Existing snapshots stay until you press **Delete snapshots**.
  Deleting snapshots also removes the reports that use them.
- To make the first comparison for an older saved site, SiteGrab saves a
  baseline snapshot before its next update.
- Ads, dates, counters and rotating banners can change on every update.
  The report compares page text, so these can appear as changes.
- `sitegrab` in Terminal does not create snapshots or change reports.

## Notes and limits

- Without Chrome render (clear the tick in the app, or leave out
  `--render-js` in Terminal), SiteGrab does not run JavaScript. It parses
  HTML, CSS and script files to find the files they name. A page that
  builds all of its text in the browser, or a script that builds a file
  address from data at run time, can still look empty or different from the
  live page.
  A template literal with `${...}` is one such case: SiteGrab does not
  guess its value. With Chrome render, Chrome runs the scripts, but the
  page can still differ: a click, a sign-in or data from another service
  is not replayed.
- Use **Open site** or `sitegrab serve` for pages with modules, `fetch()` or
  absolute paths. A `file://` address is not enough for them.
- WebGL and WebAssembly pages need a current browser. Some sites also need
  a web server or data from another service, and those parts will not work
  from the saved copy.
- Some Python builds on macOS, including the one from python.org, have no
  certificate list. SiteGrab then loads the macOS list itself. If a site
  still fails the certificate check, check the Mac's date and time, or
  update macOS.
- A link that returned an error still points to a local name that does not
  exist. The link stays broken, as on the original site.
- macOS disks are usually not case sensitive. SiteGrab keeps `A.html`
  and `a.html` apart. The second file gets a short hash in its name, for
  example `a_8f3a2b1c.html`, and links in the saved pages point to it.
  The folder keeps these names, so a later run does not swap them.
- A later run checks the saved files for updates and keeps the file names
  in `manifest.json`. Use `--overwrite` to download new copies and replace
  the saved files. A stopped download continues on the next run.
- A server can send a compressed type that this Mac cannot unpack, for
  example Brotli without the `brotli` tool. SiteGrab then reports an error
  and saves no file, instead of a damaged file. See
  [Compression](#compression).
- Sitemap and build-manifest pages count toward `--pages`. A site with a
  very large sitemap or route list stops at that limit. SiteGrab reports
  how many pages the sitemap added and how many routes a manifest found.
- A missing or broken build manifest is not an error; it is only a hint.
  A dynamic route (`[slug]`, `:slug` or `*`) is skipped, because SiteGrab
  cannot know its real address.
- SiteGrab obeys `robots.txt` by default. Use `--ignore-robots` only when
  you have permission from the site owner. `--no-robots` is an older alias
  for the same flag.
- The default User-Agent, Accept and Referer headers look like a desktop
  Chrome browser. Some sites still block a download with a JavaScript
  challenge or a sign-in.
- `robots.txt` is checked under the name SiteGrab, even when a browser
  User-Agent is sent. A custom User-Agent does not change this check. Use
  `--ignore-robots` only when you have permission from the site owner.
- Download only sites you have the right to copy. The tool is for personal
  reading saved copies, backups of your own site, and research.

## App settings

Press **Settings** in the top bar to change preferences shared by all
sites. They live in `~/.sitegrab/settings.json`.

- **Default download folder and options** sets the folder for new
  downloads and the starting depth, maximum pages, Chrome rendering,
  scrolling and external files. **More default download options** covers
  request speed, saved files, sitemaps, robots.txt, cookies, user agent
  and page filters. You can still change the options on the home screen
  for one download.
- **Appearance and text size** chooses System, Light or Dark, and Small,
  Medium or Large text.
- **Browser and Chrome location** chooses the system browser or Google
  Chrome for **Open**, and an optional Chrome program path for rendering
  and **Save what I see now**. Leave Chrome location empty to find Chrome
  automatically.
- **Standalone server profiles** opens server profiles that are not linked
  to a saved site.
- **Restore defaults** resets the default download folder, download
  options, appearance, text size, default browser and Chrome location.
  Saved sites and server profiles do not change.

## Files

```
SiteGrab.app          Mac app with one window, Start and Stop buttons
LICENSE               MIT License
macapp/               Mac app source, icon source and build script
Launch SiteGrab.command  older launcher: opens the page in a browser
bin/sitegrab          command line program
sitegrab/engine.py    download engine
sitegrab/buildmap.py  find routes in build manifests
sitegrab/compression.py  unpack gzip, deflate, Brotli and Zstandard
sitegrab/sitemaps.py  read sitemap XML and text
sitegrab/render.py    optional headless Chrome control
sitegrab/rewrite.py   HTML, CSS and script link scanner
sitegrab/jsparse.py   small JavaScript tokenizer and address reader
sitegrab/cssparse.py  small CSS tokenizer and address reader
sitegrab/paths.py     URL to file path mapping
sitegrab/serve.py     local viewer server
sitegrab/search.py    saved-site index, library search and viewer search box
sitegrab/changes.py   compressed text snapshots and change reports
sitegrab/servers.py   server templates, check and local server manager
sitegrab/site_profiles.py  saved-site settings and server profile rule
sitegrab/code_runner.py  Custom code sandbox and limits
sitegrab/templates/   plain text server templates
sitegrab/ai.py        optional AI field fill and key storage
sitegrab/openers.py   open pages and folders on each system
sitegrab/preferences.py  app-wide settings shared by all sites
sitegrab/interactive.py  find exercise tests and rewrite their forms
sitegrab/java_runner.py  compile and run Java tests in a sandbox
sitegrab/webui.py     local web interface server
sitegrab/webui_report.py  standalone change report page
sitegrab/webui_fields.py  request field checks for the web interface
sitegrab/webui_sites.py  saved-site state and actions
sitegrab/webui_servers.py  local server profile actions
sitegrab/webui_assets.py  load and join the page files
sitegrab/ui/          page markup, style and browser script
pyproject.toml        package metadata and command
selftest.py           self-test with a local test website
tests/                test groups called by selftest.py
macapp/release.py     build the app and ZIP; check bundled copies
```

## Self-test

```sh
python3 selftest.py
```

The test starts a small website on this Mac, downloads it, and checks every
saved link. It also checks the release build and copies. It removes its
files when it ends.

## License

SiteGrab is available under the MIT License. See [LICENSE](LICENSE).
