# NVR Timeline

The cameras of my Reolink recorder on one page in Home Assistant, with a time track below them: slide it, and every camera shows
that moment. I made it for my own house and a few friends.

**It is here as it is, without support.** I don't answer questions, help with other setups or take requests. Use it if it fits, or
fork it and build on it.

<p align="center"><img src="docs/slide.webp" width="320" alt="Sliding back through a day: every camera follows"></p>

<sub>The house in the picture doesn't exist. It is a small 3D scene, shown by the real app.</sub>

## What it does

- **Live:** every camera at once, in Low or High, with talk, light and siren where a camera has them.
- **Back through time:** one slide, up to 30 days.
- **Recordings** play from any moment, straight from the recorder. A part of them can be downloaded as one file.
- **People, cars, animals and who rang** are marks on the time track and a list with pictures: the recorder's own detections.
- **Other cameras** that Home Assistant shows live, a Ring doorbell for example, stand beside the recorder's. They are live only.

## What it needs

- Home Assistant OS on a PC or a Raspberry Pi with a 64-bit system.
- A Reolink recorder with its HTTP (or HTTPS) and RTSP ports on. It was made with an NVS8, firmware 3.6; no other was tried.
- For Ring cameras: Home Assistant's Ring integration.

## Install

1. In Home Assistant: **Settings > Apps > Install app**, the three dots, **Repositories**, add `https://github.com/momousta/nvr-timeline`.
2. Install **NVR Timeline**. Home Assistant builds it itself, which takes a few minutes. On its **Configuration** tab, type in the
   recorder's address, user and password.
3. Start it, then **Open Web UI**.

Everything else is in the [documentation](nvr_timeline/DOCS.md).

## What it can see and do

- It talks to the recorder and to nobody else. (A Ring camera's video comes from Ring, as in Ring's own app.)
- Its page has no port of its own. It opens inside Home Assistant, for whoever is logged in there.
- The app can't reach Home Assistant or its files, and has Home Assistant's highest security rating (8). Its page reads the user's
  language and how they like times written from Home Assistant, and shows the cameras added from there, with their lights and sirens.
  It asks as whoever is looking, so nobody sees or switches there what Home Assistant wouldn't let them.
- The recorder's password stays in the app and is never written to a log.

## For building on it

Sliding doesn't touch the recorder. The app reads one picture of every camera every 10 seconds and packs twelve of them into one
file, at four levels of detail; the browser keeps a handful of those files in memory, so every step only draws. At rest, the
recorder's own recording plays from that moment.

```sh
cd web && npm ci && npm test && npm run build                                 # the page: nvr_timeline/app/static/view.js
cd nvr_timeline && pip install -r requirements.txt pytest && python -m pytest  # the app
./dev.sh                                                                      # run it without Home Assistant
```

The tests talk to a recorder made of code (`nvr_timeline/tests`), so they need no camera.

## License

Copyright (C) 2026 momousta. [AGPL-3.0](LICENSE) or later, without any warranty. Parts by other people, and what was learned from
them, are in [THIRD_PARTY.md](nvr_timeline/THIRD_PARTY.md). This project has nothing to do with the companies Reolink and Ring.
