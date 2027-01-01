# Changelog

## 0.11.0 (2027-01-01)

- **Indoor cameras.** Any camera can be one: the last of the round buttons below the time track, **What to show**. What it sees shows in its own
  view then, and no longer on the page of all cameras. Whose events that page shows is chosen there too: **Outdoor**, **Indoor** or **Both**.
- **A recorded camera that stands still for some seconds, or whose stream breaks off for a moment** (`record_days`), goes on as soon as
  something comes again. That took a few seconds more each time.
- **Under *Cameras from Home Assistant*** the cameras of your own go2rtc aren't offered a second time any more, hidden ones included.
- In go2rtc's list of who reads a stream, this app is `nvr-timeline` now wherever nobody watches: recording, pictures, alerts.

## 0.10.0 (2027-01-01)

- **A camera that no recorder records can be recorded here, around the clock:** `record_days` under *Single cameras*, for one from your own
  go2rtc. Every moment of those days plays and can be downloaded, and its time track has a picture every 10 seconds, all from that one
  stream. It is stored as the camera sends it: 1 Mbit/s is 11 GB a day.

## 0.9.2 (2026-12-30)

- **Recordings on an iPhone** play with the same player as everywhere else now. Apple's own, used there until now, is only the second way: on iOS 27
  it can stay in a jump to another moment for good (an event tapped while a recording plays, the time track moved), without a word. It also went
  on asking for recordings that had been closed, and the recorder was busy with those. A player that was closed gets nothing any more, also on a
  page from before this version.
- **iOS 27 freezes a video** that jumps to its moment after it was started and before its first picture. Ours jump first now. One that
  stands still all the same is pushed after a second, and after six the other player has its turn.
- **Sideways on an iPhone** nothing lies under the notch or the round corners any more, and *Full screen* shows the whole picture.
- **After an update** a phone's Home Assistant app went on with the old page, for days if nobody closed it. It takes the new one now when
  somebody comes back to it.
- The app's log says once that a recording plays on somebody's device, and why when one doesn't.
## 0.9.1 (2026-12-30)

- **An iPhone in Low Power Mode plays recordings.** They stood still there, without a word: in that mode a video may only start in the very moment
  of a tap, and ours start a little later, when the recorder has answered. Now the tap that opens something counts for what follows. Where the
  phone still refuses (opened from a message), the page says so, and one tap starts it.
- **Cameras glow** while you slide the time track, each in the colour of what it saw at that moment.

## 0.9.0 (2026-12-28)

- **Names from an AI** for this app's own alerts and for who rings: "Amazon delivery" instead of "Person", on the phone and in the list. Off
  until an administrator chooses one of Home Assistant's AIs (the bell, *Set up*). It then gets a photo of each alert about a person or *Motion*, and of who rings.
- **The key to Home Assistant** is out of reach now for the part of the app that reads what comes from outside. A small program of its own
  has it and lets a few things through. None of them can open, switch or disarm anything. What those are is in the documentation.
- Home Assistant's newer way for apps to ask (a socket instead of the network) is used where it is there.
- **On your own dashboards:** a button of your own for the moment on the screen (`homeCameras.moment`).
- While the recorder isn't connected yet, its form keeps up on a page that shows other cameras already.

## 0.8.0 (2026-12-27)

For a house that has more already. Who doesn't use it only notices the first three points.

- When Home Assistant's Reolink integration has the recorder too, the cameras' lights and what they see come from there: at once, and the
  recorder isn't asked. On Android, a button opens the moment in the Reolink app.
- When the options name every camera, their order there is the page's.
- The page says so when the recorder no longer answers or refuses the login.
- **On your own dashboards:** the whole view, or one live camera, as cards.
- **Your own go2rtc:** its streams on this page, over WebRTC, also of cameras that aren't on the recorder. Their live views are recorded.
- **Photos and clips of your own automations** as the list of what happened, with names.
- Your own timers for the bell, a script of yours for the sirens, and clips and frames for your scripts.
- It may read one more folder of Home Assistant's, `media/snapshots`. Its security rating stays the highest (8).

## 0.7.0 (2026-12-27)

- **A simpler first start.** Nothing has to be typed on the Configuration tab: the page asks for the recorder's password, mostly knows its
  address, and switches on the recorder's ports it needs. **More it can do** leads to the rest.
- **Alerts.** The bell on the page: the phones you choose are told when a camera sees a person, a car or an animal, with a picture and a
  moving one. A camera can be snoozed, there or on the message.
- **Answer,** for a doorbell that comes from Home Assistant: when somebody rings, those phones are called. One tap opens the door's
  picture with sound and microphone.
- **A Ring camera's past,** when Ring-MQTT is there too: pictures for the time track, and videos of rings, of motion and of what
  somebody watched live. No Ring subscription is needed. **Room for videos** says how much they may take.
- For this the app may now use Home Assistant's API, and has one folder in its media, for the messages' pictures. Its security rating
  stays the highest (8).
- Safer: go2rtc, which fetches the live video, no longer gets to see what this app knows from Home Assistant.

## 0.6.0 (2026-12-26)

The first version outside the house it was made for.

- Every camera of the recorder on one page: live in Low or High, talk, light, siren, photos.
- The time track: slide it, and all cameras show that moment. The last days are filled in from the recorder's own recordings.
- Recordings play from any moment, and a part of them can be downloaded as one file.
- People, cars, animals and who rang, from the recorder's own list.
- Cameras from Home Assistant on the same page: a Ring doorbell, or any other it shows live.
