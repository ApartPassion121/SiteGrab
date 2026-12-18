SiteGrab server templates
==========================

Each template is a plain text file. Open one in TextEdit. Change a value
after the = sign. A line that starts with # is a note. There are no JSON
commas or quotes.

The fields
----------
name        A short name for your server.
template    The template id. Keep it.
mode        files, relay, open, command, or code. Keep it for the type.
folder      The folder to serve, or the folder to run the command or
            Python file in. Start with / or ~.
port        The local port. 0 means any free port.
start       The start file for Files and Live relay, such as index.html,
            or the Python file to run for Custom code, such as server.py.
spa         yes when a clean address should go back to start.
read_only   yes when a form submit should get a local "not sent" reply.
cookies     A JSON cookies file, for Relay + sign-in or Save what I see now
            on a Live site only profile.
target      A live http(s) address, for Live relay or Live site only.
command     The program to start, only for Game server.

Saved sites
-----------
Each saved site has a Settings button in the app. It fills the folder and
shows the server and connection settings for that site. If the site has no
server yet, the folder check shows a likely setup. Press Add server to save
it. Open then starts that server profile. If a site has no server profile,
Open uses the simple viewer. If several server profiles use the folder,
choose one in Settings before changing the start page or connection.
Profiles for other folders stay in the Local servers panel.

In Settings, Use saved files turns the relay off. Fill missing files from
the live site turns the relay on and needs internet. SiteGrab remembers
this choice for that site. The live address and cookies file stay saved
for the server profile while the relay is off, but the local server does
not use them then. With the relay off, saved scripts can still make their
own network requests. SiteGrab does not block them. A mode is not fully
offline unless network access is blocked and tested.

Common choices
--------------
Files                  A saved site served from this Mac without the relay.
Single-page app        A page whose script changes the address.
Game files             A browser game with WASM, models or sound.
Media files            Video, audio or PDF, with range requests.
Read-only forms        Read a page with a form, without sending it.
Live relay             Ask the saved site for missing GET files.
Relay + clean URLs     A single-page app plus the live relay.
Relay + sign-in        A private saved site with a cookies file.
Live site only         No local server; open the live address, or save a
                       read-only copy of the page you see in Chrome.
Game server            Start a server program you already have.
Custom code            Run one small Python file in a sandbox.

Limits
------
The folder check is a hint. It reads only local files and cannot find
every request that a script builds while it runs. When a site needs a
backend, it says in plain words: This site needs a live server, a copy
will not work. Then it marks Live site only. A local server cannot take
the place of a backend.
A WebSocket, a form post, a payment or a sign-in needs Live site only.
A relay needs internet. Roblox still needs Roblox's servers. A Game server
is only as good as the program you install.

Custom code runs one Python file in a sandbox. The app can write a
starter server.py in the folder that serves its files. The Python file
must be plain UTF-8 text and 100 KB or smaller. It can read its folder
and system files. Each run gets a private temp folder that it can write
in; SiteGrab removes that folder on Stop. It cannot write files in its
folder. On macOS it runs under a sandbox: it can write only its log and
the temp folder, cannot start other programs, and can use the network
only to listen on 127.0.0.1. On Linux it needs bwrap (bubblewrap): it
gets a read-only folder view, but it can start other programs and use
any network address. It gets 30 seconds of CPU time, 1 MB of log output
and 128 open files. There is no memory cap. The code is yours; read it
before you run it.
