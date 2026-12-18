# Kåre The Smart Butler

![Version](https://img.shields.io/github/v/tag/dursnif/KTSB?label=version&sort=semver)
![License](https://img.shields.io/badge/license-Personal%20Use-blue)
![Docker](https://img.shields.io/badge/docker-ghcr.io%2Fdursnif%2Fkaare-blue)
![Platform](https://img.shields.io/badge/platform-x86--64%20Linux%20%7C%20Windows-lightgrey)
[![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-dursnif-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/dursnif)

**A private AI butler for your home. It runs on your own machine, you talk to it by voice or chat, and after a
one-time Docker install you set up almost everything in a web page.**

KTSB gives your household one assistant, called *Kåre* by default (you can rename it). It controls your smart home
through **Home Assistant**, understands what your **Frigate** cameras see, plays things on your TVs and speakers, and
remembers each person in the family. It runs locally with an open model from **Ollama** (or vLLM for more speed), so
your conversations, memories and camera pictures stay on your own hardware.

**Most AI frameworks add intelligence to the smart home. KTSB uses the smart home as part of how it understands its surroundings.**

![KTSB Dashboard](docs/dashboard.jpg)

---

## What it is like to live with

> **You:** Turn off the lights downstairs.
> **Kåre:** Five of the six lights on the ground floor are off. The hallway lamp hasn't confirmed yet.

> **You:** Was anyone at the front door while we were away?
> **Kåre:** One person at 14:12. Want to see the picture?
> *(When a camera sees one person it can't name, you may get a «Was it you?» card in the chat.)*

> **You:** Show the doorbell live on the TV.
> *(The living-room TV shows the moving picture and stops by itself after two minutes, a time you set in the GUI.
> Without the word «live», Kåre sends a still picture.)*

> **You:** Find a pancake recipe and put it on the kitchen screen.
> *(The recipe comes up as a card with the ingredients and amounts as the website gives them. This works on recipe
> sites that publish their recipes in the standard recipe format, which most large sites do.)*

> **You:** Remind me every weekday at 07:30 to take the bins out, on the kitchen speaker.

> **Your 9-year-old:** Can you turn on the lights in my room?
> *(That works. Children get a child-friendly Kåre and the tools you allow for their role; web search and new camera
> analysis are off for children by default.)*

These examples assume a 27B model on a GPU (see [Is it for you?](#is-it-for-you)).

---

## Everything is in the web interface

KTSB is built for people who don't want to live in a terminal. After a one-time install with Docker, almost every
part of the system is set up and maintained from the browser:

| You want to… | Where |
|---|---|
| Get started | A **setup wizard** (opened from a banner after your first login) for your location, an extra household member, how much to switch on, where the AI model runs, and integrations |
| Pick and download an AI model | **Settings → LLM / Models**: switch to *Expert*, open *Manage model* on a role's card, paste a name from ollama.com and click *Pull model* |
| Give it a name and a personality | **Settings → Assistant Settings**: name, hot-word, five personality levels from *Minimal* to *Complete*, or your own text (*Custom*) |
| Connect Home Assistant, Frigate, MQTT, Plex | **Integrations**, one tab each, with connection status |
| Name your rooms and devices your own way | **Rooms and aliases**: places and floors come from Home Assistant, and you add your own names on top |
| Add speakers, TVs and voice satellites | **Nodes**: 14 types, including Chromecast (also Nest), AirPlay, DLNA, Snapcast multi-room, Google/Android/Samsung TV and Wyoming satellites |
| Add family members | **Users**: PIN, role (child, teen, young adult, adult, admin), tool permissions per role, voice enrollment, remote access level |
| Update KTSB | **Maintenance → Update KTSB** (Docker installs): checks the signatures, keeps the current version, health-checks, and **rolls back by itself** if the update fails |
| Back up and restore | **Maintenance**: backup points (up to five), restore with PIN, download as ZIP |
| Understand a setting | **Settings → Explanations** explains the settings in plain language. A **Basic/Expert** switch hides the advanced fields |
| Check that everything works | System check, service status and restart buttons in **Maintenance** |

Two optional extras need a line in `.env`: HTTPS (so phones can use the microphone) and the VPN. Local Wikipedia
search is also set up by hand today.

A few of the pages, from a test install of v1.12.0 (names and addresses are examples):

| Users and what each role may do | Models per role |
|---|---|
| [![Users page: roles and tool permissions](docs/gui-users.png)](docs/gui-users.png) | [![Settings, LLM / Models](docs/gui-models.png)](docs/gui-models.png) |
| **Rooms from Home Assistant** | **Maintenance** |
| [![Rooms and aliases page](docs/gui-rooms.png)](docs/gui-rooms.png) | [![Maintenance page: system check and service restart](docs/gui-maintenance.png)](docs/gui-maintenance.png) |

---

## What makes it different

**It tells you the truth about what happened.** Home Assistant answers «OK» even for a device that doesn't exist.
For lights and switches turned on or off, covers and media players, KTSB checks the device's real state afterwards
and says *done*, *sent but not confirmed* or *not found*. When Miss Library quotes a source, code checks that the
quote is really in it. When something could not be saved, Kåre says so.

**A family, not just one user.** Everyone has their own PIN, memory and conversation history, and a lost PIN can be
recovered with a 24-word phrase. Roles decide what each person may do, and code checks this at one entrance that every request, timer and voice
reply passes; it is not left to the AI. Seeing stored camera pictures and starting a new analysis are separate
permissions. A voice that KTSB does not recognise on an outdoor speaker node, or on a node that is not set up, cannot
control devices. A person who switches off «Frigate may track me» is from then on seen only as
an anonymous person, and KTSB no longer stores their name.

**It remembers and gets to know you.** Short-term memory for the conversation, long-term memory across weeks, a
profile per person, and notes Kåre sorts himself. Every night it compresses memory and reviews the day. It may
propose improvements, but **nothing changes without an admin's yes**.

**A small team behind one voice.** *Miss Kåre* adds a short human comment when something matters. *Miss Library*
looks things up and quotes her sources. *Mechanic* investigates technical problems with read-only tools (an admin can
allow exact sudo commands per machine). *Jing and Jang* (optional) are inner voices that reflect in the background.

**Built to be maintained by someone who isn't a developer.** Releases are signed, updates roll back by themselves,
and every config change keeps the previous version.

**Your data stays home.** Conversations, memories, camera pictures and user data stay on your machine. Two things can
send data out, and both are off until you set them up: a cloud model, and image generation through a cloud key. What
goes out by default (web search, weather, update check) is listed in
[What stays home](#what-stays-home-and-what-goes-out).
The cloud model is switched off by default (**Settings → LLM / Models → Cloud LLM**). When an admin switches it on,
only roles allowed to use it can reach it (by default teens and older, not children), and for those roles Kåre may
also use it on his own when a question needs it. While it is off, every way to it is closed, and Kåre says so.

---

## What it can do

| Area | Highlights |
|---|---|
| **Smart home** | Lights (dimming and colour), switches, fans (on/off), covers (open/close), thermostats (on/off and temperature), media players, scenes and scripts through Home Assistant. Rooms and floors («the lights downstairs»), your own device names, history («was the heating on all week?») |
| **Cameras** | «Is anyone outside?», events per camera and time, face names from Frigate (each person can opt out), «Was it you?» question cards, an anomaly score per camera and hour that learns what is normal over about two weeks, alerts when you're away, and a Security page listing detections by how unusual they are |
| **Screens and speakers** | Spoken answers on any speaker, pictures and live camera on TVs, recipe cards, YouTube, NRK TV/Radio, Plex in one step, internet radio, TV remote control (Android/Google TV, Samsung) |
| **Voice** | Whisper speech recognition in 16 languages (NB-Whisper for Norwegian), Piper voices, recognises who is speaking, Wyoming voice satellites |
| **Everyday** | Shopping list, personal reminders, one-off and repeating timers, weather, recipe cards, image generation (with an image service you connect) |
| **Knowledge** | Web search through a bundled private search engine (SearXNG) with trusted sources, background search while you keep talking, optional Norwegian law (Lovdata), optional local Wikipedia (advanced, set up by hand today) |
| **Family and access** | Roles, parent oversight, home/away mode that notices when you're back, remote access over WireGuard VPN with per-user levels (local only / AI only / full access) |
| **Languages** | Interface in Norwegian, English and German |

Every feature in detail: [docs/capabilities.md](docs/capabilities.md).

---

## Is it for you?

KTSB is small. The language model is what's big, and **the model decides how capable Kåre is**:

| Setup | What you get |
|---|---|
| **27B model on a 24 GB+ NVIDIA GPU** | KTSB as intended: picks the right tool, controls the house, remembers, searches, and says when it doesn't know |
| **9B model on CPU only** (the default) | A way to *try* KTSB. Conversation works, tool use is unreliable, and answers take from about a minute to over ten |
| **Model on another machine** | Point each role at it under Settings → LLM / Models. KTSB itself needs under 1 GB RAM and less than one CPU core (measured with the default `medium` profile) |

You also need Docker on an **x86-64** machine (Linux or Windows 10/11), and for the smart-home parts a running Home
Assistant and optionally Frigate. KTSB runs next to them and connects over the network. The images are built for
x86-64 only: Apple Silicon Macs and ARM boards such as the Raspberry Pi are not supported or tested.

The details are in [Hardware in detail](#hardware-in-detail) and [What's actually been tested](#whats-actually-been-tested).

---

## Who made this

KTSB started in June 2025 with someone who doesn't code and has never written a line of it by hand: about eight
months of copy-paste between ChatGPT and the terminal, then Claude from late February 2026, and Claude Code directly
in the terminal from April 2026. The vision, the architecture, the decisions and the everyday testing in a real home
are the owner's. The goal was simple: the local-AI features people talk about, for ordinary households, without the
terminal.

---

## Hardware in detail

KTSB runs via **Docker**, so it needs nothing else installed by hand. It is tested on Windows 11 and runs every day on
Linux. It needs an x86-64 machine; an Intel Mac with Docker Desktop has not been tested, and Apple Silicon and ARM
are not supported (see *What's actually been tested*).

What you need comes in two parts: KTSB itself, which is small, and the language model it talks with, which is not.
The model can run on the same machine or on another machine in your network (**Settings → LLM / Models**).

**1. KTSB itself — without a language model: under 1 GB RAM and under one CPU core, also during a chat.** Measured on
our Windows 11 + Docker Desktop test machine, default profile `medium`, the 13 KTSB containers without a language
model (median of three rounds at idle; during three chats with tool calls, sampled every 2 seconds):

| | KTSB alone |
|---|---|
| **RAM** | about **0.7–0.8 GB** at idle, about **0.85 GB** at the peak of a chat (the API is the largest, ~170 MB) |
| **CPU** | under 1 % at idle; about half of one core at the peak of a chat |
| **Disk** | about **6 GB** for the images + about **1 GB** for the data folder at the start (mostly the vector database reserving room for its empty collections) |
| **GPU** | none |
| **OS** | x86-64 Linux or Windows 10/11 with Docker |

The `full` profile (speech models downloaded and loaded at start) uses more — not measured. Camera image analysis is
off in the shipped settings, so the load of the camera pipe is not measured either.

**2. The language model.** What it needs depends on the model you pick — the sizes are in the table under
[Choosing an AI model](#choosing-an-ai-model) (the default 9B is about 6.6 GB, the 27B about 17 GB). Its RAM or GPU
memory comes on top of KTSB's when it runs on the same machine. Measured: the built-in Ollama with the 9B on the CPU
(32k context) holds about **8 GB RAM** while the model is loaded and uses every core it can get while it answers (8 on
our test machine). The 27B on a GPU has not been measured in Docker. A 24 GB+ NVIDIA GPU runs the 27B, the full main agent;
without a GPU the 9B runs on the CPU, slowly (see below).

**Everything on one machine with the built-in Ollama and the 9B:** about **30 GB** free disk (images about 15 GB with
Ollama + the 6.6 GB model + data). With the model on another machine, KTSB needs its own ~7 GB plus room for what it
stores over time.

### What to expect from the model you run

Be honest with yourself about this one — it decides what the main agent can do:

- **27B on a 24 GB+ GPU — KTSB as intended.** The main agent picks the right tool, controls the house, remembers, searches, and tells you when it doesn't know.
- **9B or smaller (the default on a fresh install) — basic mode.** Conversation works. Tool use is unreliable: it may skip a search, pick the wrong tool, or state things it has no source for. Speed on CPU only, measured on two machines: on our development machine (12–18 threads in use) the first answer after start takes several minutes, later answers about a minute; on an 8-core laptop (Ryzen 7 8745H, no GPU) it took about 6 minutes to read one search result and about 13 minutes for one question with web search (our Windows test, November 2026). Speed depends heavily on the CPU; without a GPU the 9B is a way to try KTSB, not KTSB.
- **Cloud** — off until you set it up; it does not run the main agent's tools.

A smaller model is a way to try KTSB, not the finished experience. A tuned KTSB-sized small model is an idea we are
working towards — not a promise.

**No Home Assistant or Frigate?** That is fine too. KTSB works as a standalone AI assistant and you can add integrations whenever you are ready.

**Already running Home Assistant or Frigate?** KTSB's own code is lightweight — it is the LLM behind it that is demanding. Running KTSB on the same machine as Home Assistant or Frigate can cause KTSB to introduce delays on those systems instead of the other way around. A separate machine, even a modest one, keeps everything responsive.

### What's actually been tested

This is a one-person hobby project, not a company with a QA team. In short — the full log is linked at the end.

**Where it runs every day:** the developer's own house, on Linux with two NVIDIA GPUs and the 27B main agent —
**directly on the machine (systemd), not in Docker**. Features run there before a release. What only exists in a Docker
install or a first-time setup is tested in clean Docker installs instead.

**How v1.12.0 was tested:** in December 2026, on three machines: a Windows 11 PC with Docker Desktop, and two Linux machines
(Ubuntu 24.04 with an NVIDIA card, Ubuntu 26.04 with only an Intel GPU). What ran where is a table in the
[test log](docs/testing.md#v1120--december-2026).

- fresh installs from the release bundle on all three: 13 containers up, no restarts, no errors from
  KTSB in the logs (without the built-in Ollama; the chat tests used a 27B on another machine)
- the one-time login code on all three: the old public PIN is refused, the code works once, then your own PIN
- an update from v1.11.1 on Windows with users and settings in place, done by hand the way the updater does it: every setting and
  user kept. Then the update button itself and «Go back», on Windows and on Linux, with the signed release
  candidates from GitHub: signatures checked, everything kept
- the access check, run inside the installed system on Windows and Linux: an unknown person is refused, the household and an admin are
  let through (not tried there with a real unrecognised voice); a timer set and fired;
  the cloud switched off while a key was saved
- a copied and a moved install folder: updates are refused, and nothing is written to the old folder

**How v1.11.0 was tested:** on a separate Windows 11 PC with Docker Desktop, an AMD laptop CPU, 32 GB RAM and **no
GPU Docker can use**, in November 2026, with the 9B on that CPU and the house's 27B over the network:

- a fresh install from the release bundle, the model download from the GUI, and starting with Home Assistant,
  Frigate, MQTT or a sound device missing (no crash loops, honest messages)
- notes, lists, timers, web search, law lookup, roles, backup/restore and the night sequence — checked against the
  stored files and logs, not only the replies
- the camera pipe against a real Frigate: episodes, «Was it you?» cards, see-vs-analyse per role
- speech, pictures, live camera and recipes on a Google TV and a Nest Hub, also while YouTube plays
- the three personality levels Minimal, Standard and Complete on the same 12 prompts (4/12, 11/12, 10/12 tools called)
- a security sweep of every API route, without a login and as a teen
- the signed images and release bundle checked with cosign

**The update button** was tested for real: a v1.10.3 install with data was updated to v1.11.0 from the Maintenance
page in about two minutes — signatures checked, no rollback, all data, users and settings kept. On upgrade, child and
teen roles gain «see stored camera pictures» (untick under Users if you don't want that).

**Not tested:** macOS (Intel) · Apple Silicon and ARM (not supported) · a GPU inside Docker · a notification all the way to
a phone · the VPN in Docker · again for v1.12.0: the built-in Ollama and its model download, speech, web
search, backup/restore and the setup wizard (last tested with v1.11.0) · Linux behind its own HTTPS address with a visitor from outside · real Plex playback, a
Samsung screen page and a microphone satellite on the Docker install · weeks of running in Docker.

**Known issues:**

- In Docker, the VPN button on the Users page cannot make a client; use wg-easy's own page instead.
- «Go back» goes one version back, to the one you updated from. Your data stays as it is.
- Do not use the update button with two KTSB installs on one machine: it can replace the other install's containers.
- When you update from v1.11.1, its page shows nothing for up to a minute after you press (it takes a save point), and after
  a failed try the old error can stay. At the end it can say that the update service does not answer, or offer the same version
  again. Wait, do not press again, and reload the page. Fixed from v1.12.0.
- The «Minimal» personality is much weaker at tools; new installs start at «Complete».
- On CPU only, the 9B backup model can time out (120 s) on a cold start, and answers with web search can take over ten
  minutes on a laptop.
- Volume on a Cast screen by name needs Home Assistant for now.
- A TV returned to its home screen after live camera is called «standby» in the reply.
- A timer can promise to speak on an install with no speaker; it then comes to the chat instead, with the reason.
- After you switch the household language, a short or unclear message may still get an answer in the old language for
  a few turns; a clear message is answered in its own language.
- In onboarding, «External LLM server» only sets the address of the roles that use the Ollama API — for vLLM, LM Studio
  or another OpenAI-compatible server, change the provider afterwards under **Settings → LLM / Models**.
- For temperature, scenes, scripts and dimming, Kåre reports what it sent to Home Assistant; the real state is not
  checked yet.

**Fixed in v1.12.0** (the full list is in the update panel and on the release page):

- Saving another person's profile no longer loses their encrypted private part.
- Saving tool permissions no longer puts back an older agent setting.
- Update and rollback never touch the old folder of a moved or copied install. The update *to* this version is run by
  v1.11.1's updater, so do not move or copy the KTSB folder before it.
- A Home Assistant address set in the GUI works at once; a vLLM address ending in «/v1» no longer breaks the model.
- Logging out ends that login for good, and Mechanic's sudo needs both the node's switch and an exact command.
- On Linux, the install files belong to you again after an update. v1.11.1 left them to root, so `setup.sh` stopped.
- The update page shows progress from the first second, also after a reload, and a second press is refused at once.
- Every request, timer and voice reply passes one access check (roles, home or away, cloud switched on or off).
- After a web search or other outside text, Kåre may not control anything in the same round — now also media, timers
  and lists, not only lights. He asks first; answer «yes» in a new message.
- The ordinary logs share one size limit (2 GB by default). The oldest lines are removed at night.
- A name Frigate claims for a face or plate is no longer written to the raw camera log.
- Phone notifications are now really sent to Home Assistant (a bug stopped every one of them); a recipe whose ingredients come as one line no longer splits
  into letters.
- `setup.sh` is written to work with macOS's older bash and sed (not tried on a Mac yet); on Linux an Intel GPU gets the `medium` profile, as on Windows.

**Fixed in v1.11.1 — if you are on v1.11.0:**

- **«Go back to v1.10.3» on the Maintenance page leaves the GUI waiting forever.** v1.11.0 wrote a setting that v1.10.3
  misreads, so its browser page is blocked. Update before you go back. If it already happened: open
  `configs/settings.yaml`, delete the line `cors_origins:` and the line `- "same-host"` under it, then run
  `docker compose restart kaare-api`.
- **A fresh v1.11.0 install can lock you out** («Temporary PIN has expired») if the first login comes more than an hour
  after setup. Since v1.11.1 the default PIN no longer expires, and an install that is already locked out is let in
  again at start: set `KTSB_VERSION=v1.12.0` in `.env`, then run `docker compose pull` and `docker compose up -d`.
  Then log in with the one-time code from `docker compose logs kaare-api` (the old default PIN no longer works).

**Known issue when you go back to v1.10.x:** if you go back to v1.10.x, that version's page says «the update failed»
— that is the old version's wording; nothing failed, and your data is untouched. It cannot be changed in v1.10.x.

**Full test log, including October's round and how to check the signatures yourself: [docs/testing.md](docs/testing.md).**

If you hit a problem, especially on a GPU install, [open an issue](https://github.com/Dursnif/KTSB/issues).

---

## Getting started

### Step 1 — Install Docker

Docker is a tool that packages software into self-contained boxes that run the same way on any computer. You do not need to install Python, databases, or any other programming tools — Docker handles all of it.

KTSB's images are built for **x86-64** (ordinary Intel/AMD PCs). Apple Silicon Macs and ARM boards such as the
Raspberry Pi are not supported.

**Windows:** Download and install [Docker Desktop](https://www.docker.com/products/docker-desktop/). During installation it will ask you to enable WSL 2 (a Linux environment that runs inside Windows — Docker needs it) — say yes. Restart your computer when prompted.

After restarting, **open the Docker Desktop application itself** (find it in your Start menu, not just a terminal) and wait for it to say "Docker Desktop is running" — this can take a minute. Every command in the steps below needs Docker Desktop actually open and fully started first, not just installed — running a command too early gives a confusing error instead of a clear "Docker isn't running" message.

> **If Docker Desktop shows an unclear error instead of asking about WSL 2 during install:** this happened during our own testing — Docker Desktop doesn't always prompt for WSL 2 automatically. Open PowerShell **as Administrator**, run `wsl --install`, restart your computer, then open Docker Desktop again.

**macOS (Intel only, not tested):** Download and install [Docker Desktop](https://www.docker.com/products/docker-desktop/). Open it once to finish setup, and — same as Windows — make sure it shows as running before continuing. On a Mac with Apple Silicon (M1 or newer) KTSB is not supported.

**Linux:** Follow the [Docker Engine install guide](https://docs.docker.com/engine/install/) for your distribution. For NVIDIA GPU support, also install the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html).

Verify Docker is working by opening a terminal and running:
```
docker info
```
You should see a long list that includes a **Server** section. If it ends with an error instead (for example «cannot connect» or «error during connect»), Docker is installed but not running — open Docker Desktop (Windows/macOS) and wait until it shows as running, then try again. (`docker --version` is not enough for this check: it answers even when Docker is not running.)

---

### Step 2 — Download KTSB

There are two ways; both give the same install.

**The release file (no extra tools needed — the simplest way on Windows, which has no git built in):** download `ktsb-docker-<version>.tar.gz` from the [latest release](https://github.com/Dursnif/KTSB/releases/latest), unpack it, and open a terminal inside the folder — **PowerShell** on Windows, **Terminal** on Mac or Linux. Use the release file, not GitHub's «Download ZIP» — the ZIP carries no version, so the update button stays off.

**With git** (if you have it — on Windows it can be installed with `winget install Git.Git`):

```bash
git clone https://github.com/Dursnif/KTSB.git
cd KTSB
```

---

### Step 3 — Run setup, then start KTSB

The setup script checks your hardware (GPU or CPU), asks one or two questions and writes `.env`.

- **«Include built-in Ollama? [Y/n]»** — Ollama is the program that runs the AI model. Answer **Y** (the default, just press Enter) unless you already have Ollama or another LLM server running somewhere; without one, KTSB has no model to answer with. It adds a large download (see below).
- **«Convert now? [Y/n]»** — only asked if you downloaded with git (with its release tags; a shallow `--depth 1` clone is not asked). Answer **Y**: it lets KTSB update itself from the Maintenance page later (your files stay where they are; `git pull` is then no longer used). Setup then writes down the most recent release tag your download is based on as the installed version, and KTSB runs that release's images. With the release file this question does not appear — that folder is updatable as it is.

**Linux / macOS:**
```bash
./setup.sh
docker compose up -d
```

**Windows (PowerShell):**
```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1
docker compose up -d
```
(Windows blocks scripts by default; `-ExecutionPolicy Bypass` allows this one script, this one time. We ran it
on Windows 11 with scripts blocked, in Windows PowerShell 5.1.)

Docker Compose 2.24 or newer is needed — current Docker Desktop and Docker Engine already have it.

**Your own compose changes** go in `docker-compose.override.yml` (Docker Compose reads it on its own; updates never
replace it). With a GPU, setup writes that file to give Ollama the GPU. It is setup's file as long as its first line
starts with `# Auto-generated by setup`. Setup only rewrites or removes it then. If you edited it, setup first copies
it to `docker-compose.override.yml.bak-<date+time>` and tells you. To make the file yours, remove that first line.
After that, setup never touches it again. If it needs GPU lines, it prints them so you can add them yourself.

The first start downloads the Docker images. Measured on the v1.11.0 test images (as `docker images` shows them, unpacked): about **6 GB** without the built-in Ollama, about **15 GB** with it. The download itself is compressed and much smaller — roughly **1.5 GB** without Ollama and **5 GB** with it (our estimate from the test images; the release page shows the exact sizes). The AI model itself comes on top, when you pull one under Settings → LLM / Models (the 9B model is about 6.6 GB). On a slow line this takes a while. You only need to do this once — future starts are quick.

Watch the progress:
```bash
docker compose logs -f
```
Press `Ctrl+C` to stop watching logs. The services keep running in the background.

---

### Step 4 — Open the browser

Go to **http://localhost:5173/login** in your web browser. From another device at home, use the machine's address instead:
`http://<address of the KTSB machine>:5173/login`.

> **What the browser may say:**
> - **«Not secure»** next to the address, from another device: the connection inside your home is not encrypted. Anyone who can
>   listen on your home network could read it, also your PIN. Never open port 5173 or 8000 in your router; from outside, use the VPN
>   or your own HTTPS address.
> - **A full-page warning** at `https://localhost`: KTSB made that certificate itself, so the browser does not know it. You do not
>   need that address. With your own hostname (see [Voice input](#voice-input)) KTSB gets a real certificate and the warning goes away.

Log in as **`admin`** with the **one-time code** setup showed you. You also find it in the window where you started
KTSB, with `docker compose logs kaare-api`, or in the file `state/users/first_login_code`. You then choose your own
PIN. (There is no public default PIN; an existing install whose admin never changed the old default PIN gets a
one-time code the same way.)

**Windows and Mac (Docker Desktop):** KTSB cannot see where connections come from there, so it cannot tell home from
away. A new install treats such connections as *not at home*: everyone logs in with their own PIN, and users who may
only use KTSB at home are refused. You can change this under **Settings → General → At home or not?** (it shows once
such a connection has been seen). An install updated from v1.11.1 keeps treating them as *at home*, as before, and
asks the admin to choose. On Linux this only concerns a browser on the KTSB machine itself (`localhost`).

After the PIN change you land on the admin page. A banner, **«Complete setup →»**, opens the onboarding wizard:

1. **Profile** — your location (town, postal code, country, coordinates) and timezone, used for weather and local search
2. **User** — optionally add a household member with a PIN (min. 6 digits); you can skip this
3. **Distribution** — choose how much of the system to enable (start with *Medium*)
4. **LLM source** — the built-in Ollama, or your own LLM server elsewhere in the network
5. **Integrations** — connect Home Assistant (URL and token), Frigate, MQTT, Plex and others (you can skip this and do it later)
6. **Done** — go to the dashboard

Then pull your first AI model under **Settings → LLM / Models** (see [Choosing an AI model](#choosing-an-ai-model)),
set the language under **Settings → General**, and give the assistant a name under **Settings → Assistant Settings**.

---

## Connecting Home Assistant

In the KTSB admin panel, go to **Integrations → Home Assistant**.

You need two things from your Home Assistant install:

**1. The URL** — the address you use to open HA in your browser. Usually something like `http://homeassistant.local:8123` or `http://192.168.1.x:8123`.

**2. A long-lived access token** — this gives KTSB permission to control HA on your behalf.

To create one: in Home Assistant, click your profile picture in the bottom-left corner → **Security** → scroll down to **Long-lived access tokens** → **Create token** → give it a name like *KTSB* → copy it and save it somewhere safe.

Paste the URL and token into **Integrations → Home Assistant** in KTSB and save. That is it — the address is used at once, without a restart.

**Setting up device names** — the main agent understands room names and device nicknames you define yourself. Open the **Rooms and aliases** page to map your own names (like *"the bedroom lamp"*) to Home Assistant entity IDs. The alias editor has a search function to help you find the right entity.

---

## Connecting Frigate

In KTSB admin, go to **Integrations → Frigate**.

You need:
- **Frigate URL** — the address of your Frigate instance (e.g. `http://192.168.1.x:5000`)

For real-time motion event detection, also connect **MQTT** under **Integrations → MQTT** with your broker address and credentials. This lets the main agent react to Frigate events as they happen.

On the same **Integrations → Frigate** tab, in *Expert* mode, you choose which cameras the main agent should monitor, what objects to watch for (people, cars, animals), confidence thresholds and minimum duration.

### What KTSB remembers from your cameras

Once Frigate is connected, KTSB keeps its own memory of what the cameras saw (the **Frigate user**, on by default; it does nothing until Frigate is connected): each detection, situations grouped across cameras, and a few pictures per situation. A name from Frigate's face recognition is checked against the picture when the face is large and clear enough; otherwise it is kept marked as unverified. A person who turned off «Frigate may track me» (on the Users page) is not stored by name from then on.

- **Encrypted on disk.** Names, descriptions and pictures are stored encrypted with a key that is kept on the machine. KTSB's own backups leave the key out, so such a backup on a NAS or a lost disk cannot be read without it. A copy of the whole `state/` folder includes the key — keep such a copy as safe as the machine. On Linux, copy it with sudo (see *Updating*), or the key is left out. If you restore a KTSB backup on a *different* machine, KTSB cannot read the old camera memory there.
- **Light by default.** The steps that ask the main model to describe a whole situation frame by frame and write a conclusion are **off** (Integrations → Frigate → **Modules**). On a small machine that model is the one KTSB answers you with, so turning them on can make answers slower while the cameras are busy.
- **Size limits** for the camera memory are set on the same tab (**Storage limits**, in Expert mode). In this version they only log what would be deleted until you switch off the trial mode there.

---

## Choosing an AI model

After the onboarding wizard, open **Settings → LLM / Models**, switch to *Expert*, turn on **Manage model** on a
role's card, paste the model name from [ollama.com](https://ollama.com) and click **Pull model**. No command line
needed.

| Your GPU VRAM | Recommended model | Size | How we have used it |
|---|---|---|---|
| No GPU (CPU) | `huihui_ai/qwen3.5-abliterated:2b` | 1.9 GB | Not tested by us as the main agent — expect very limited tool use |
| 4–6 GB | `huihui_ai/qwen3.5-abliterated:4b` | 3.3 GB | Ran Miss Library in our tests; not tested as the main agent |
| 8–16 GB | `huihui_ai/qwen3.5-abliterated:9b` | 6.6 GB | Runs Miss Kåre, Mechanic and Miss Library in our house every day; the fresh-install default (basic mode as main agent) |
| 24 GB+ | `huihui_ai/Qwen3.6-abliterated:27b` | 17 GB | Our main agent until August 2026 — the full main agent (see *What to expect* above) |

A fresh install expects `huihui_ai/qwen3.5-abliterated:9b` for every role (main agent, Miss Kåre, Library, Mechanic) on the built-in Ollama — pull that one first. One model for all roles uses less memory and keeps things simple. On a smaller machine, switch all roles to a smaller model instead; with a 24 GB+ GPU you can move Kåre to the 27B. You can assign each agent its own model later under **Settings → LLM / Models**.

**Why abliterated models?** KTSB is a multi-agent system — agents evaluate each other, inspect logs, and ask sensitive questions internally. Standard models can refuse these internal requests, breaking the pipeline. Abliterated variants have the refusal direction removed, which makes the whole system more reliable. Abliteration is not one method: variants differ in how much they change the model, and a heavier edit can cost quality. The recommendations above are from [huihui_ai on Ollama](https://ollama.com/huihui_ai) because they are easy to pull and we have run them.

**What we run ourselves.** The house KTSB is developed in runs a different main agent than the table above: `orcarouter/Qwen3.8-27B-Uncensored` — a Qwen3.8 27B with a single refusal direction removed, ranked first in a public comparison of 12 abliterated Qwen3.8-27B variants ([abliterlitics.dev](https://abliterlitics.dev), October 2026). We quantized it ourselves to NVFP4 for vLLM, calibrated on KTSB-shaped conversations (system prompt, tool definitions, thinking and tool calls — no user data), Norwegian Wikipedia text and some English and German chat, so Norwegian stays clean after quantization; the model's speculative-decoding (MTP) head is kept for speed. This build is **not published**, and NVFP4 needs an NVIDIA Blackwell GPU — so it is not in the table, and nothing in KTSB depends on it.

**Multimodal:** All recommended models understand both text and images. For the full agent setup — main agent, Miss Kåre, Library, and Mechanic — using the same multimodal model across all roles ensures camera snapshots and images can be passed between agents without gaps.

**Extended thinking:** Qwen3 models can pause and reason before answering complex questions. Turn it on under **Settings → LLM / Models** in Expert mode: the main agent has its own setting, and Miss Kåre, Library, Mechanic and the backup model share one.

**Prefer cloud?** Under **Settings → LLM / Models**, the cloud role takes an address and API key for an OpenAI-compatible provider. The shipped template points at the Hugging Face router; NVIDIA NIM and OpenAI work the same way. The cloud role is switched off by default (**Cloud LLM** on the same page), and it has no tools of its own. When it
is on, only roles with the online permission (by default teens and older) can reach it — by asking for it, or through
Kåre using it on his own.

---

## Voice input

Browsers require HTTPS for microphone access. For voice input to work, KTSB needs to be served over HTTPS.

KTSB includes **Caddy**, which obtains a free Let's Encrypt certificate automatically. You will need a free dynamic DNS hostname from [DuckDNS](https://www.duckdns.org/).

1. Create a free account at [DuckDNS](https://www.duckdns.org/) and register a subdomain — e.g. `mykaare.duckdns.org`
2. Set it to point to your home's public IP address (shown on the DuckDNS dashboard)
3. Open ports **80** and **443** in your router (search for *port forwarding* in your router's manual)
4. Open your `.env` file and set `KAARE_DOMAIN=mykaare.duckdns.org`
5. Restart: `docker compose up -d`

Voice input will work as soon as the certificate is issued — usually within 30 seconds of first start.

Access KTSB at `https://mykaare.duckdns.org`. From inside your own network this needs a router that lets you reach
your own public address from inside (often called *NAT loopback* or *hairpin NAT*).

> For local use without voice, the default `KAARE_DOMAIN=localhost` works fine.

---

## Service profiles

Set `COMPOSE_PROFILES` in your `.env` file to control which optional services start:

| Value | What starts | When to use |
|---|---|---|
| *(empty)* | Core: API, GUI, HA gateway, HA log bridge, semantic memory service, Argus log monitor, Qdrant, SearXNG, Caddy, voice bridge, night runner, updater | You run your own LLM server elsewhere |
| `ollama` | + Built-in Ollama LLM server | The default; leave it out when you use your own server |
| `medium` | + BGE-M3 embedding service | Local wiki search, Argus search, better «Relevant now» |
| `full` | + BGE-M3, and the speech-to-text model and a Piper voice are downloaded and loaded at start | When you want voice input and output |
| `vpn` | + WireGuard (wg-easy) | Remote access, see below |
| `inner_voices` | + Jing and Jang | Optional background inner voices |

The voice bridge (port 8011) runs in every profile: it is how KTSB sends speech, pictures, NRK, YouTube, Plex and web pages to speakers and TVs (Cast, DLNA) and steers TVs with their own remote protocol (Android TV, Samsung). Without `full` it downloads no speech models at start — only if someone actually uses speech.

```
# .env — what setup writes (ollama,full when it finds a GPU)
COMPOSE_PROFILES=ollama,medium
```

---

## Remote access (VPN)

To access KTSB securely from outside your home network, enable the built-in WireGuard VPN service.

> ⚠️ **Not tested with the wg-easy version KTSB now pins (15).** wg-easy 15 is a rewrite: by its own documentation it
> no longer reads `WG_HOST` / `PASSWORD_HASH` and sets the host and admin password in a browser wizard on first
> start instead. The steps below were written for the older wg-easy and may not work as written. Until this is
> checked, follow [wg-easy's own documentation](https://wg-easy.github.io/wg-easy/) for the first start.

**Requirements:** a public hostname (DuckDNS recommended — you can reuse `KAARE_DOMAIN`) and UDP port 51820 open in your router.

### Setup

1. Open port **51820 UDP** in your router's port forwarding settings.
2. Generate a password hash for the VPN management web UI:
   ```bash
   docker run --rm ghcr.io/wg-easy/wg-easy:15 wg-easy --hash YourPassword
   ```
3. Add to your `.env` file:
   ```
   WG_HOST=mykaare.duckdns.org
   WG_PASSWORD_HASH=$$2a$$12$$...   # note: $$ escapes $ in Docker .env files
   ```
4. Add `vpn` to `COMPOSE_PROFILES` in `.env`:
   ```
   COMPOSE_PROFILES=ollama,medium,vpn
   ```
5. Restart: `docker compose up -d`

The VPN management UI is now available at `http://your-machine-ip:51821`. Add a client there, download its config or scan the QR code, and connect from your phone or laptop.

### Per-user access levels

In **Users**, set each user's remote access level. It applies to every connection KTSB counts as not at home
(on Windows and Mac, see *At home or not?* in Step 4). On Docker Desktop, KTSB cannot see whether a connection
comes through the VPN; it follows the *At home or not?* choice:

| Level | What it allows |
|---|---|
| **Local only** | Access only from your home network |
| **AI only** | Chat and memory from outside, no smart home control |
| **Full access** | All features available remotely |

New users start at **Full access**. Restrict individual users under Users if needed.

> **Note:** The VPN service requires `NET_ADMIN` and `SYS_MODULE` kernel capabilities. These work on standard Linux hosts. Some cloud VPS providers restrict kernel modules — check your host's documentation if wg-easy fails to start.

---

## Updating

From v1.10, update from the GUI: **Maintenance → Update KTSB**. It checks GitHub for a newer release and, after
you enter your PIN:

1. saves a backup point (marked «automatic», it does not count against your five),
2. checks that the release files and images are signed by KTSB's own release workflow,
3. downloads the new images while KTSB keeps running, then switches over,
4. checks that KTSB answers with the new version — and puts the previous version back by itself if not.

The button needs an install made with `setup.sh` / `setup.ps1` (Step 3). Updates are never installed on their
own, and never while the night sequence runs. Do not move or copy the KTSB folder right before an update from
v1.11.1 — that version's updater does not check for it yet.

Your configuration, state, and data live in folders outside the Docker images and are kept. On the first start
of a new version, KTSB adds any new settings to your files in `configs/` — values you set and your comments stay;
an empty value may get the new default. KTSB copies the whole folder to `configs/.history/_snapshots/` first, and
every save from the settings pages keeps the previous version of that file in `configs/.history/<file>/` (the newest
20 per file).

**Backing up or moving the KTSB folder yourself:** on Linux, the master key and the secrets (`state/system_master.key`, `configs/*.env`) are owned by root. Back up and copy the folder with sudo (for example `sudo tar` or `sudo rsync -a`), otherwise the key is missing and encrypted data cannot be read after a restore.

After an update from the GUI, the first time you run `docker compose up -d` yourself, Docker Desktop recreates
every container once. That is expected.

### Updating from v1.9 or older (once)

Getting from v1.9 to the update button takes one manual update — run these in your KTSB folder:

```bash
git pull
./setup.sh              # Windows: powershell -ExecutionPolicy Bypass -File .\setup.ps1
docker compose up -d
```
Answer **yes** when setup offers to make the install updatable. We tested this on Windows with a v1.9 install
that had changed settings, two users and encrypted chat history: settings, logins and memory were all kept.

Your settings are kept. The GUI keeps your configuration in `configs/` and the shipped templates live in
`configs_default/`; files you never changed are replaced by the new templates on the first start, files you changed
keep your values (a copy of the folder is saved to `configs/.history/_snapshots/` first).
Setup keeps your git history as `.git-before-ktsb-updater` — after that, updates come from the GUI, not `git pull`.
If you edited `docker-compose.yml`, move your changes to `docker-compose.override.yml` first; setup warns you.
Setup keeps that file as described under *Your own compose changes* in Step 3.

If you use speakers on your network (ESP32, Chromecast, Home Assistant media players), set
*Settings → LLM / Models → Piper → LAN address for speakers* once after the upgrade — Docker cannot detect it.

---

## What stays home, and what goes out

KTSB runs on your own hardware. **Conversations, memories, camera images and user data stay on your machine** —
unless you set up a cloud model.

Some things do go out with the default settings, because the feature cannot work otherwise:

- **Web search** — the search words go to public search engines (through the bundled SearXNG), and KTSB then
  opens the pages it found. When a question is about your area, the town or country from your settings is
  added to the search.
- **Weather** — your location (latitude and longitude) goes to the weather service when someone asks. When someone
  asks about another place by name, the name is looked up with OpenStreetMap's search (Nominatim).
- **Update check** — when an admin opens the Maintenance page, KTSB asks GitHub whether a newer release exists.
- **First voice start** (`full` profile) — the speech models download from Hugging Face.

The web interface's fonts ship with KTSB itself — opening the GUI contacts no font service.

Everything else that reaches the internet — cloud model, image generation, Brave Search, Norwegian law, tide
data, model downloads, a HTTPS certificate — happens only after you switch it on or click it. The full list,
with how to switch each one off: [docs/capabilities.md](docs/capabilities.md#what-leaves-your-machine).

---

## For developers

Code-mounted mode — edit files on disk without rebuilding images:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d
```

Edit a Python file → `docker compose restart kaare-api` (~5 seconds) → done.

For a full breakdown of every feature, agent, tool, and service profile: [docs/capabilities.md](docs/capabilities.md)

---

## Project layout

```
configs/        ← Your configuration, written by the GUI (YAML + .env secrets)
configs_default/ ← Shipped templates; missing files are copied into configs/ on start
state/          ← Runtime state and databases (users, memory, knowledge, timers, Qdrant, backups)
models/         ← Models downloaded from the GUI (speech, semantic memory)
logs/           ← Service logs
kaare_core/     ← Shared Python library
services/       ← Embedding, voice, agents
frontend/       ← React/Vite GUI (TypeScript)
```

---

## License

Free for personal, educational and non-commercial use. Commercial use (hosting it for customers, bundling it
into a product, or running it in a business) needs a separate license — see [LICENSE](LICENSE). This is KTSB's own
license, not an OSI open-source license.
