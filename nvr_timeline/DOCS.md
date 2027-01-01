# NVR Timeline

Every camera of a Reolink recorder (NVR) on one page in Home Assistant: live, and back through time by sliding. Made for one
house and a few friends; it comes as it is, without support.

## Setting it up

1. Start the app, then **Open Web UI** (*Show in sidebar* gives it a place in Home Assistant's menu).
2. The page asks for the recorder's address, user and password. Home Assistant often knows the address already. Only an administrator
   of Home Assistant can do this.
3. It finds the cameras by itself, with their names, lights, sirens and speakers. **More it can do** on the page shows what else there
   is and what is missing for it: messages on the phones, Ring cameras, talk. The line goes away when all of it is done.

The app needs two of the recorder's ports: **HTTPS** or HTTP, and **RTSP**. When they are off, it switches them on. The recorder lets
only its administrators do that; with another user, turn them on in the Reolink app: the recorder's settings, Network, Advanced,
Port settings.

## On the page

- All cameras, live. A tap opens one; swipe its picture for the next one, pinch or double-tap to zoom.
- **Low / High:** High is the camera's full picture. Many cameras send it as H.265, which some devices can't show; then Low
  goes on.
- **Talk** speaks through the camera. The microphone needs Home Assistant over https.
- **The time track:** slide it, and every camera shows that moment. It keeps going like any list; pinch it to see minutes or
  days, tap it to go there, or choose a day with the button below. **Live** goes back to now. ▶ lets the time run (1, 5 or 15
  minutes a second). Inside a camera, the track is a film of its pictures.
- **What the cameras saw:** people, cars, animals, who rang and parcels are marks on the time track, and a list with pictures
  below it. Tap one and its recording plays from its beginning. The coloured buttons show only that kind for the moment; the
  button after them switches a kind off for good, on every device (no pets? switch Animals off). It is the recorder's own
  list, the same detections as in the Reolink app; movement without a name is left out.
- **Indoor cameras:** that same button (**What to show**) has a switch for each camera that is indoors. What it sees shows only in its own
  view then. With **Outdoor**, **Indoor** or **Both**, at the top there, you choose whose events the page of all cameras shows. It is the
  same for everybody, and the alerts on the phones stay as they are.
- **Recordings:** inside a camera, stop at a moment of the past and the recorder's own recording plays from there. Double-tap
  the right or left of the picture for 10 seconds on or back.
- **Download** keeps a part of the recording as one MP4: drag its two ends, watch just that part, then download it. At most an
  hour at a time in Low, 15 minutes in High.
- **Photo** saves what is on the screen, named by camera and time.
- **Light** and **Siren** are there for the cameras that have them. A siren asks first, and stops by itself.

## A Ring doorbell, and other cameras

Any camera that Home Assistant shows live can be on this page too, beside the recorder's.

1. Add it to Home Assistant. For Ring: **Settings > Devices & services > Add integration > Ring**, with your Ring email, password
   and the code Ring sends you.
2. To talk through it, switch on **Two-way audio** in **Settings > System > Labs**, or under **More it can do** on the page.
3. For a Ring camera's past, install the app [Ring-MQTT](https://github.com/tsightler/ring-mqtt-ha-addon) too, as its own
   documentation says. This page finds by itself what belongs together.
   The notifications in the Ring app have to stay on: Ring-MQTT hears of a ring and of motion the same way, and Ring's Smart
   Notifications hold some of them back. To silence that app, mute it in the phone's own settings.
4. On this app's page, tap the last of the round buttons below the time track (**What to show**). Under *Cameras from Home
   Assistant*, switch the camera on. Everybody who opens the page has it then.

- It has live video, sound and photos, and talk, light and siren where Home Assistant has them. A bell shows while somebody rings.
- On the page with all cameras a Ring camera is live for a minute after you open it, then it rests on its last picture: while it is
  live, Ring may not tell what moves there. (Somebody who rings is told.) A tap always shows it live. A camera on a battery is live
  only after a tap.
- The app never sees the Ring login. The page asks Home Assistant itself for the live video, as whoever is looking.
- Any other camera is live only. Its last live picture is kept in the browser it was seen in, until you switch the camera off here
  or log out.
- A Ring *alarm* isn't a camera, and Home Assistant's Ring integration doesn't have it. Ring-MQTT brings it to Home Assistant.

## What is kept of a Ring camera

With Ring-MQTT a Ring camera has a time track and a list like the others. No Ring subscription is needed for it.

- **Pictures:** a wired camera sends one every 30 seconds. For a camera on a battery, set its *Snapshot mode* in Home Assistant to
  *All*: then it sends one every 10 minutes.
- **Videos:** half a minute from when somebody rings, 20 seconds when something moves, and everything that somebody watches live after
  opening the camera on this page. The camera needs a few seconds to wake up, so a video begins that much later.
- **What to show > Record motion** switches the motion videos of a camera off. One on a battery has to be charged more often with them.
- **Download** saves the video that is on the screen.
- They are kept as long as **Days of pictures** says, and as long as they fit into **Room for videos** (half a minute takes about
  4 MB). When there are too many, what somebody only watched goes first, then the oldest.
- They are only here: not at Ring, and not in Home Assistant's backups. Everybody who can open the page sees them, and can switch
  cameras on and off here.
- While a camera is switched off here, nothing new of it is kept, and nothing is shown. What is there already stays until it is too
  old, and shows again when the camera is switched on.

## When somebody rings

The phones you choose are called, with **Answer**. For a doorbell that comes from Home Assistant (above), and phones with the Home
Assistant app.

1. Tap the bell on the page. Under *Who is told*, switch the phones on.
2. **Try it now** sends them a message like a real one.

- **Answer** opens the door's picture with sound and microphone on. (After a try, the microphone waits for a tap.) **Look** only
  shows it.
- Answer opens the microphone only within 5 minutes of the ring. After that, the message just shows the door.
- The first time, the phone asks whether Home Assistant may use the microphone. It needs Home Assistant over https, like Talk.
- With Ring-MQTT, the message gets a picture of whoever rang a few seconds later, and then a moving one, without a second sound.
- On Android the messages have a channel of their own, *Doorbell*: its sound is chosen in the phone's settings.

## Alerts

The same phones can be told what the cameras see. At first they are told nothing.

1. Tap the bell on the page. Under *What is told*, tap the person, the car or the animal beside a camera. A Ring camera has *Motion*.
2. The next time, the bell shows **Snooze for**, and this choice is under **Set up**.

- A message comes in the moment the recorder knows it, then with a picture and a moving one, without a second sound. The recorder
  decides what is a person: how it does that is set in the Reolink app.
- A tap on it shows the camera: live for two minutes, later the recording of that moment.
- **Snooze 2 h** keeps that camera quiet on everybody's phone; **Snooze…** lets you choose how long. It keeps recording. A doorbell
  still rings. **Siren** opens the camera and asks first.
- **Names from an AI:** "Front – Amazon delivery" instead of "Front – Person". Off until an administrator of Home Assistant chooses one, at the
  end of **Set up**. Home Assistant has to have an AI that can look at pictures, Google Gemini for example (**Settings > Devices & services >
  Add integration**). From then on it gets a photo of each alert about a person or *Motion*, and of who rings, always with the same
  question: what is clearly visible, and never who somebody is. The first message never waits for it. The name comes with the moving picture
  or a little later, and the list on the page has it too. Alerts about cars and animals aren't shown to it.
- The same kind seen again within 40 seconds is the same visit, and not told twice.
- A phone takes at most 500 messages a day from Home Assistant, and an alert with its pictures is three (four, when a name comes late). So
  after about 80 alerts a day they come without pictures and names, and after 160 they stop until midnight UTC: the rest is kept for the doorbell and for Home Assistant's
  own messages. A camera on a busy street is better left without alerts for cars.
- On Android the messages have a channel of their own, *Cameras*.
- The choice is the same for everybody, and everybody who opens the page can change it.

## On your own dashboards

The same view as cards: all cameras, or one of them.

1. Copy the file [`dashboard/nvr-timeline-cards.js`](https://github.com/momousta/nvr-timeline/blob/main/dashboard/nvr-timeline-cards.js)
   into Home Assistant's folder `config/www`.
2. In **Settings > Dashboards**, the three dots, **Resources**, add `/local/nvr-timeline-cards.js` as a *JavaScript module*. Load the
   page again.
3. Add a card by hand:

```yaml
type: custom:home-cameras   # every camera over one time track; best alone in a view of the type "panel"
```

```yaml
type: custom:home-camera    # one camera, live; a tap opens the whole view over the page
camera: ch0                 # the recorder's first camera is ch0, or the id you gave it
name: Yard                  # optional; false: none
```

- The file is small and brings the rest from the app, behind Home Assistant's login. So it is the same for every version of the app.
- With `camera:`, a page of `home-cameras` belongs to that camera and opens it at once. Then a link to that page can say more:
  `?t=<time in ms>` opens it at that moment, `?answer=1` with sound and microphone, `?alerts=1` with the sheet that snoozes its alerts.
- `bottom: 84` keeps so much free for a bar at the bottom of the dashboard. A link to `#camera-alerts` opens the alerts' sheet on any page.
- A small live picture (`home-camera`) wakes a sleeping camera up. The page with all of them doesn't.
- **A button of your own for the moment on the screen,** for a script or a page of yours. It gets the camera, the time in ms, and what was
  opened from the list (`{ t, kind, name }`) or null:

```js
homeCameras.moment = { label: "Keep this", cameras: ["ch0"], run({ camera, t, event }) { /* … */ } }; // small, beside Photo; cameras: optional
homeCameras.open("ch0", { t, moment: { label: "Use this moment", run } });                            // large, to pick a moment this one time
```

  `icon` (optional) is an SVG path. The view stays open until `homeCameras.close()`. `homeCameras.house()?.can.moment` says whether the app has this.

## Together with what you have

None of this is needed. It is for a house that already has a go2rtc, or automations of its own for its cameras. The options are there
once *Show unused optional configuration options* is on.

**Home Assistant's Reolink integration** is used by itself when it has this recorder at the same address: for the cameras' lights, and what
they see right now. On Android, a button at the top of a camera then also opens this moment in the Reolink app. (It finds the recorder there by
a hash of its number, the UID.)

**Your own go2rtc.** Give its address (and login), and name the streams under *Single cameras*. They are then shown from there, over
WebRTC: without the second of delay. The browser asks two public servers (Cloudflare's and Google's STUN) for its own address then, as
WebRTC does. go2rtc has to have its usual ports, 1984 and 8554, and WebRTC has to work there already.

| Under *Single cameras* | |
|---|---|
| `channel` | The camera's number on the recorder, from 1. Without it, the camera is only in your go2rtc |
| `stream`, `stream_high` | Its streams there: Low and High |
| `stream_h264` | For a camera whose `stream` is H.265 (Ring): the same as H.264, for devices that can't show H.265 |
| `record_days` | For a camera without `channel`: it is recorded here around the clock, and that many days are kept (below) |
| `stream_record` | The stream that is recorded. Without it: `stream_high`, or else `stream` |
| `id` | Lower-case letters, digits and `_`. Its pictures are kept under this name: choose it before the first ones |
| `name`, `rotate`, `hidden` | As above |
| `sleeps` | Live only when somebody opens it: for a camera without `channel`, a Ring camera for example. (Those of the recorder are always read) |
| `talk` | It has a speaker, and its stream takes a microphone |
| `zoom` | How far the picture is zoomed in for Answer: `1.5` |
| `light`, `siren` | What its buttons switch: `light.garage`, `switch.garage_siren`. With a script for the sirens (below), `siren` only says whether it sounds |
| `rings`, `moves` | What tells that somebody rings or that something moves: a `binary_sensor` or an `event` |

Once every camera is listed, the page has that order. The live view of a camera without `channel` is recorded while somebody watches it,
wherever that is, with date and time on it, and kept like the videos of a Ring camera (above), in the same **Room for videos**. A program that
reads such a stream all day counts as somebody, too. For the date and time the video is encoded once more: that takes a part of one core
as long as somebody watches.

**Recorded around the clock** (`record_days`). A camera that isn't on the recorder gets recordings like those that are: every moment plays, a
part can be downloaded, and the time track has a picture every 10 seconds. What the camera sends is stored as it is. So it takes hardly any
computing, but room on Home Assistant's disk: a stream of 1 Mbit/s is 11 GB a day.

- The video has to be H.264 or H.265 without B-frames, as nearly every camera sends it, and the sound AAC; any other sound is left out. The
  camera sends all day then: not for one on a battery.
- The files are in this app's own folder, an ordinary MP4 for every hour, and never in a backup. When the disk has less than 5 GB left, the
  oldest go early.
- With fewer days, what is older goes within ten minutes. When a camera isn't recorded any more, its last week stays until it is a week old.
- Everybody who can open the page can watch them.

**Photos and clips of your own automations** (`clips`). They are the list of what happened then, and the recorder isn't asked for its own.
The app reads them in `media/snapshots/<id>/`, and only reads:

- `person_20261227_131415.gif`, `.mp4`, `.jpg` or `_snapshot.jpg`: what it was, and when. The same beginning is the same event. *What* is
  a word like `person`, `car`, `dog`, `motion`, `visitor`, `light_on`, `front_door_opened`.
- `person_20261227_131415.txt`: who or what it was, for the list: `2 people`.
- `snapshot_...` and `hourly_...` are no events. A camera without `channel` gets its time track from them and from the videos, and from
  `media/snapshots/_stills/<id>.jpg`, which may be saved over again and again. (Not one with `record_days`: its recording has them.)

**Alerts of your own.** If there is a `timer.<id>` for a camera, the bell starts and stops that timer: let your automations stay quiet while
it runs. The app's own alerts can stay off.

**A script for the sirens** (`siren_script`). It is called with `camera` (an id, or `all`) and `seconds` (0: stop). Its description shows in
the question before.

**For your scripts and apps** (`api_token`, at least 32 characters, sent as `Authorization: Bearer <token>`). The address is this app's host
name, from Home Assistant or another app: `http://d1fb3b45-nvr-timeline:8099`. Nobody else in your network can reach it.

- `GET /api/clip?camera=<id>&start=-3&duration=5&format=gif` (or `mp4`, `jpg`; `fps`, `width`): the last seconds of a camera of the
  recorder, from memory: it may begin up to 25 seconds ago.
- `POST /api/frames` with `{"channel": 0, "stream": "sub", "from": <ms>, "to": <ms>}` (here the channel counts from 0; `main`: High): the
  key frames of a recording, up to now, at most 3 minutes: `{"codec", "complete", "frames": [{"t", "data"}]}`, `data` in base64.

## Options

| Option | What it does | Example |
|---|---|---|
| The recorder's address, User, Password | As typed on the page at the first start. After a change here, restart the app | |
| Days of pictures | How long the time track goes back. 0: no time track | `30` |
| Days to fill in | After the first start, this many days come from the recorder's recordings. 0: it begins now | `7` |
| Room for videos (GB) | Only for cameras that aren't the recorder's: from Home Assistant with Ring-MQTT, or from your own go2rtc. The recorder keeps its own recordings, and those of `record_days` don't count | `5` |
| Ask over https, Port, Media port | Only when they aren't the usual ones (80 or 443, and 9000). The first two are set by themselves | |
| Single cameras | Not needed. For a camera that hangs on its side (`rotate`), needs another name, or shouldn't be on the page (`hidden`). `channel` is its number on the recorder, from 1 | `channel: 2`, `rotate: 90` |
| Your own go2rtc, Photos and clips, Script for the sirens, Token | *Together with what you have*, above | |
| Log | How much it writes down | `info` |

## The pictures of the time track

- One of every camera every 10 seconds, kept for a week; one a minute for two weeks; one every 5 minutes for as long as
  **Days of pictures** says (30). A camera takes about 0.7 GB in all, one with two lenses twice that.
- After the first start, the last days come from the recorder's own recordings: a picture every 5 minutes, today first. A day
  takes about 4 minutes per camera. Gaps, after a restart for example, fill in by themselves.
- They are on Home Assistant's disk, in this app's own folder, and never in a backup: the recorder has the recordings. When
  the disk has less than 2 GB left, the oldest go early, and then no new ones are kept.

## Good to know

- **Who can open it:** everybody who can log in to Home Assistant. It has no port of its own.
- **What it talks to:** the recorder, Home Assistant and Ring-MQTT, and your own go2rtc if you name one. Nobody else. The messages go
  through Home Assistant's push service, and Google's or Apple's; the photos for *Names from an AI* to the AI that was chosen.
- **What it may do in Home Assistant:** an app that uses its API gets an administrator's key. Here only a small program of its own has it
  (`app/door.py`), and the rest of the app can't get at it. That program lets through: the lists of devices, entities and services, and
  of what Home Assistant has discovered; what a sensor, an event or a camera says, and a camera's picture (the app asks for those of the
  cameras you added); a message to a phone, with a title and one of this app's own texts, which can open this app's page and nothing else,
  and its Snooze button; the question to an AI; whether a user
  is an administrator; and this app's own options, of which only the recorder's address and login can be changed. The rest is refused, and
  the log says so. Home Assistant's security rating for this app is the highest (8).
- **Home Assistant's folders:** it has one of its own, `media/nvr_timeline`, and may read `media/snapshots`, which it does only with
  *Photos and clips of your own automations*. Nothing else.
- **The pictures of the messages** are in `media/nvr_timeline`: a phone can't fetch them from
  anywhere else. Everybody who is logged in to Home Assistant can see them there, and a backup with *Media* has them. Each is deleted
  after a day. The last ones stay there while the app is stopped, and after you removed it.
- **What its page asks Home Assistant:** your language, how you like times written, and the cameras you added from there, with their
  lights and sirens; what its Reolink integration has of the recorder's cameras; and what you name in the options: lights, sirens, sensors, the
  script, and the timers. For an administrator, also whether two-way audio is on. All of it as whoever is looking, with their rights.
- **The load on the recorder:** one connection per camera, always, for the pictures and everybody who watches Low; one more for
  each camera somebody watches in High, and one for the alerts. A recorder carries only so many: the one this was made with restarts at about 28.
- **The load on Home Assistant:** on a small PC 5 to 25% of one core, and about 350 MB of memory. On a Raspberry Pi: not known yet.
- **An iPhone** needs iOS 17.1 or newer. In Low Power Mode it may want one more tap before a video plays; the page says so.

## What it was tried with

One recorder: an NVS8 with firmware 3.6. Other Reolink recorders may work or not; the page and the log say what goes wrong.

Ring-MQTT 5.9 with a real doorbell and a real camera: pictures and videos. The recorder's word for the alerts, and switching a port of it
on, with the real one; a first start with all ports off only with a made-up one. Home Assistant's own Ring integration, talk and Answer
only with a made-up doorbell in a real Home Assistant (2026.12), and made-up phones. On a real iPhone the page, but Answer not yet. The names with Google Gemini. *On your own dashboards* and *Together
with what you have*: in the one house that has all of it.

## When something is wrong

The page says what it knows, and the app's **Log** tab more. The login is never written there; the cameras' names, the
recorder's address in your network, when somebody rang or was seen, the name of a phone that can't be reached, and how a recording
played on somebody's device (`A recording on somebody's device: ...`; the kind of device and browser, not whose it is) are.

## License

AGPL-3.0 or later: free to use, change and pass on, with its source. The parts by other people are in `THIRD_PARTY.md`. This
project has nothing to do with the companies Reolink and Ring.
