# 0.58.0: Token usage, UV index and better routine suggestions

## New

- **See how many tokens your models use.** Under **Capabilities → Models**, Mira's page now shows for each model the
  calls and the tokens (input, the part from the cache, output) of today, yesterday and the last 7 and 30 days. It
  counts from this update on. The numbers stay in your home; the exact bill is with your provider.
- **UV index and sun protection.** "Do I need sunscreen today?", "How high is the UV index tomorrow?" Mira names the
  level and from when until when protection is needed. It comes from the weather in Home Assistant, if your weather
  integration provides a UV index (Met.no, for example). Idea and rules by @LordJsus, thank you!
- **Music on the only player in the room.** If the device you speak to has no player of its own, Mira takes the only
  Music Assistant player in its room instead of asking. If there is none or there are several, she asks as before.
- **Routines with shutters set to a position.** If you often set a shutter to 20 percent on a dashboard, in the app or
  through Mira, she can now notice that too and offer to take it over.

## Fixes

- **Routine suggestions only for what people do.** Mira could offer to open the shutters at sunrise although an
  automation already did. What automations and schedules do no longer counts as done by hand, nor do a satellite's
  screen and LED ring, or devices that were unavailable for a while. Mira now looks only at devices you have exposed
  to Assist.
- **The nightly search for routines.** In homes with many devices it could fail without a word, so that Mira never
  suggested anything. It now reads the history day by day, and a failure is in the log.
- **The app's changelog in Home Assistant** ended at 0.50.0. It is complete again.

The Mira service and the integration are released together as 0.58.0 with the same notes; the integration has no
changes of its own. It works with the Mira service 0.40.0 or later.

