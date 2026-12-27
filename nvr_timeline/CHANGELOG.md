# Changelog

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
