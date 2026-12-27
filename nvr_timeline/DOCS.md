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
- The same kind seen again within 40 seconds is the same visit, and not told twice.
- A phone takes at most 500 messages a day from Home Assistant, and an alert with its pictures is three. So after 80 alerts a day
  they come without pictures, and after 160 they stop until midnight UTC: the rest is kept for the doorbell and for Home Assistant's
  own messages. A camera on a busy street is better left without alerts for cars.
- On Android the messages have a channel of their own, *Cameras*.
- The choice is the same for everybody, and everybody who opens the page can change it.

## Options

| Option | What it does | Example |
|---|---|---|
| The recorder's address, User, Password | As typed on the page at the first start. After a change here, restart the app | |
| Days of pictures | How long the time track goes back. 0: no time track | `30` |
| Days to fill in | After the first start, this many days come from the recorder's recordings. 0: it begins now | `7` |
| Room for videos (GB) | Only for cameras from Home Assistant with Ring-MQTT. The recorder keeps its own recordings | `5` |
| Ask over https, Port, Media port | Only when they aren't the usual ones (80 or 443, and 9000). The first two are set by themselves | |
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
- **What it talks to:** the recorder, Home Assistant and Ring-MQTT, nobody else. It may use Home Assistant's API, as an
  administrator: it reads the lists of devices, entities and phones, listens to the cameras you added and takes their pictures,
  sends messages to the phones you chose, and hears the Snooze button of those. For the first start it also looks there for the address
  of a Reolink recorder, and in the list of users whether whoever types its password is an administrator. The messages go through Home Assistant's push service,
  and Google's or Apple's. Home Assistant's security rating for it is the highest (8).
- **The pictures of the messages** are in the app's only folder of Home Assistant's, `media/nvr_timeline`: a phone can't fetch them from
  anywhere else. Everybody who is logged in to Home Assistant can see them there, and a backup with *Media* has them. Each is deleted
  after a day. The last ones stay there while the app is stopped, and after you removed it.
- **What its page asks Home Assistant:** your language, how you like times written, and the cameras you added from there, with their
  lights and sirens; for an administrator, also whether two-way audio is on. All of it as whoever is looking, with their rights.
- **The load on the recorder:** one connection per camera, always, for the pictures and everybody who watches Low; one more for
  each camera somebody watches in High, and one for the alerts. A recorder carries only so many: the one this was made with restarts at about 28.
- **The load on Home Assistant:** on a small PC 5 to 25% of one core, and about 300 MB of memory. On a Raspberry Pi: not known yet.
- **An iPhone** needs iOS 17.1 or newer.

## What it was tried with

One recorder: an NVS8 with firmware 3.6. Other Reolink recorders may work or not; the page and the log say what goes wrong.

Ring-MQTT 5.9 with a real doorbell and a real camera: pictures and videos. The recorder's word for the alerts, and switching a port of it
on, with the real one; a first start with all ports off only with a made-up one. Home Assistant's own Ring integration, talk and Answer
only with a made-up doorbell in a real Home Assistant (2026.12), and made-up phones. Talk on a real iPhone: not tried yet.

## When something is wrong

The page says what it knows, and the app's **Log** tab more. The login is never written there; the cameras' names, the
recorder's address in your network, when somebody rang or was seen, and the name of a phone that can't be reached are.

## License

AGPL-3.0 or later: free to use, change and pass on, with its source. The parts by other people are in `THIRD_PARTY.md`. This
project has nothing to do with the companies Reolink and Ring.
