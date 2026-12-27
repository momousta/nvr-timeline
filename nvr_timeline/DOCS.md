# NVR Timeline

Every camera of a Reolink recorder (NVR) on one page in Home Assistant: live, and back through time by sliding. Made for one
house and a few friends; it comes as it is, without support.

## Setting it up

1. On the **Configuration** tab, type in the recorder's address, user and password. Start the app.
2. **Open Web UI** shows its page (*Show in sidebar* gives it a place in Home Assistant's menu). It finds the cameras by itself,
   with their names, lights, sirens and speakers.

The recorder needs two of its ports on: **HTTP** (or HTTPS) and **RTSP**. In the Reolink app: the recorder's settings,
Network, Advanced, Port settings. The page says so when one is off.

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
2. To talk through it, switch on **Two-way audio** in **Settings > System > Labs**.
3. On this app's page, tap the last of the round buttons below the time track (**What to show**). Under *Cameras from Home
   Assistant*, switch the camera on. Everybody who opens the page has it then.

- It has live video, sound and photos, and talk, light and siren where Home Assistant has them. A bell shows while somebody rings.
- It has no past here: a Ring camera's recordings stay with Ring. Its last live picture is kept in the browser it was seen in, until
  you switch the camera off here or log out.
- Ring sends no alerts while somebody watches a camera. So a Ring camera is live on the page with all cameras for a minute after
  you open it, then it rests on its last picture. A tap always shows it live. A camera on a battery is live only after a tap.
- The app never sees the Ring login and needs no access to Home Assistant for this: the page asks Home Assistant itself, as
  whoever is looking.
- A Ring *alarm* isn't a camera, and Home Assistant's Ring integration doesn't have it. The app
  [Ring-MQTT](https://github.com/tsightler/ring-mqtt-ha-addon) brings it to Home Assistant.

## Options

| Option | What it does | Example |
|---|---|---|
| The recorder's address | Its address in your network | `192.168.1.20` |
| User, Password | The recorder's, as in the Reolink app. A user of its own works too | `admin` |
| Days of pictures | How long the time track goes back. 0: no time track | `30` |
| Days to fill in | After the first start, this many days come from the recorder's recordings. 0: it begins now | `7` |
| Ask over https, Port, Media port | Only when they aren't the usual ones (80 or 443, and 9000) | |
| Single cameras | Not needed. For a camera that hangs on its side (`rotate`), needs another name, or shouldn't be on the page (`hidden`). `channel` is its number on the recorder, from 1 | `channel: 2`, `rotate: 90` |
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
- **What it talks to:** the recorder, nobody else. The app can't reach Home Assistant or its files, and Home Assistant's
  security rating for it is the highest (8). Its page reads your language and how you like times written from Home Assistant, and
  shows the cameras you add from there, with their lights and sirens: as whoever is looking, with their rights.
- **The load on the recorder:** one connection per camera, always, for the pictures and everybody who watches Low; one more for
  each camera somebody watches in High. A recorder carries only so many: the one this was made with restarts at about 28.
- **The load on Home Assistant:** on a small PC 5 to 25% of one core, and about 270 MB of memory. On a Raspberry Pi: not known yet.
- **An iPhone** needs iOS 17.1 or newer.

## What it was tried with

One recorder: an NVS8 with firmware 3.6. Other Reolink recorders may work or not; the page and the log say what goes wrong.

From Home Assistant: Ring cameras that come in through Ring-MQTT, live. Its own Ring integration, and talk, only with a made-up
doorbell.

## When something is wrong

The page says what it knows, and the app's **Log** tab more. The login is never written there; the cameras' names and the
recorder's address in your network are.

## License

AGPL-3.0 or later: free to use, change and pass on, with its source. The parts by other people are in `THIRD_PARTY.md`. This
project has nothing to do with the companies Reolink and Ring.
