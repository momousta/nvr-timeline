# NVR Timeline

The cameras of my Reolink recorder on one page in Home Assistant, with a time track below them: slide it, and every camera shows
that moment. Ring cameras can join them; no Ring subscription is needed. I made it for my own house and a few friends.

**It is here as it is, without support.** I don't answer questions, help with other setups or take requests. Use it if it fits, or
fork it and build on it.

<p align="center"><img src="docs/slide.webp" width="320" alt="Sliding back through a day: every camera follows"></p>

<sub>The house in the picture doesn't exist. It is a small 3D scene, shown by the real app.</sub>

## What it does

- **Live:** every camera at once, in Low or High, with talk, light and siren where a camera has them.
- **Back through time:** one slide, up to 30 days.
- **Recordings** play from any moment, straight from the recorder. A part of them can be downloaded as one file.
- **People, cars, animals and who rang** are marks on the time track and a list with pictures: the recorder's own detections.
- **Other cameras** that Home Assistant shows live, a Ring doorbell for example, stand beside the recorder's.
- **A Ring camera's past**, kept at your home: pictures for the time track, and a video when somebody rings, when something moves, and
  of what somebody watches live.
- **Answer:** when somebody rings, the phones you chose are called. One tap opens the door's picture with sound and microphone.
- **Alerts:** the phones you chose are told when a camera sees a person, a car or an animal, with a picture. A camera can be snoozed.
- **On your own dashboards** too, as cards. And it works together with a go2rtc and with camera automations you have already.

## What it needs

- Home Assistant OS on a PC or a Raspberry Pi with a 64-bit system.
- A Reolink recorder. It was made with an NVS8, firmware 3.6; no other was tried.
- For Ring cameras: Home Assistant's Ring integration, and for their past the app
  [Ring-MQTT](https://github.com/tsightler/ring-mqtt-ha-addon). For Answer and alerts: the Home Assistant app on the phones.

## Install

1. In Home Assistant: **Settings > Apps > Install app**, the three dots, **Repositories**, add `https://github.com/momousta/nvr-timeline`.
2. Install **NVR Timeline**. Home Assistant builds it itself, which takes a few minutes. Start it, then **Open Web UI**.
3. The page asks for the recorder's password. Often Home Assistant knows the rest. A moment later the cameras are there.

**More it can do** on the page leads to the rest: messages on the phones, Ring cameras, talk. Everything else is in the
[documentation](nvr_timeline/DOCS.md).

## What it can see and do

- It talks to the recorder, to Home Assistant and to Ring-MQTT, to your own go2rtc if you name one, and to nobody else. (A Ring camera's video comes from Ring, as in
  Ring's own app. A message to a phone goes the way all of Home Assistant's do: through its push service, and Google's or Apple's.)
- Its page has no port of its own. It opens inside Home Assistant, for whoever is logged in there.
- It may use Home Assistant's API, as an administrator. It reads the lists of devices, entities and phones, listens to the cameras
  you added and takes their pictures, sends messages to the phones you chose, and hears the Snooze button of those. For the first start
  it also looks there for the recorder's address, and in the list of users whether whoever types the recorder's password is an
  administrator. Nothing else. Of Home Assistant's folders it has one of its own in *Media*, for the pictures of those messages, and may
  read one more, `media/snapshots`, for the clips of your own automations. Home Assistant's security rating for it is the highest (8).
- It keeps pictures of all cameras, and videos of those that aren't on the recorder, on Home Assistant's disk. Everybody who can open the page sees them.
- Its page reads the user's language and how they like times written from Home Assistant, and shows the cameras added from there,
  with their lights and sirens, what the Reolink integration there has of the recorder's, and what you name in the options (a script for the
  sirens, for example). For an administrator it also asks whether two-way audio is on, and switches it on when he taps that.
  For all this it asks as whoever is looking, so nobody sees or switches there what Home Assistant wouldn't let them.
- The recorder's password stays in the app and is never written to a log. If the recorder's HTTPS (or HTTP) or RTSP port is off, the
  app switches it on. It changes no other setting there.

## For building on it

Sliding doesn't touch the recorder. The app reads one picture of every camera every 10 seconds and packs twelve of them into one
file, at four levels of detail; the browser keeps a handful of those files in memory, so every step only draws. At rest, the
recorder's own recording plays from that moment.

```sh
cd web && npm ci && npm test && npm run build                                 # the page: nvr_timeline/app/static/view.js, dashboard/
cd nvr_timeline && pip install -r requirements.txt pytest && python -m pytest  # the app
sh dev.sh                                                                     # run it without Home Assistant
```

The tests talk to a recorder made of code (`nvr_timeline/tests`), so they need no camera.

## License

Copyright (C) 2026 momousta. [AGPL-3.0](LICENSE) or later, without any warranty. Parts by other people, and what was learned from
them, are in [THIRD_PARTY.md](nvr_timeline/THIRD_PARTY.md). This project has nothing to do with the companies Reolink and Ring.
