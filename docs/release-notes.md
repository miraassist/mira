# 0.59.0: Better web search with SearXNG, volume without music, more care with web pages

## New

- **Better web search with your own SearXNG.** If you run a [SearXNG](https://docs.searxng.org) server at home, Mira can
  now search with it. Enter its address on Mira's page under **Setup → Connections → Web search**. Its hits fit far
  better than Bing's: in our comparison with 24 everyday questions (in German) all 24 times, Bing's only 7. If it does
  not answer or finds nothing, Mira asks Bing as before. The guide says how to set it up. Idea by @Wolkiano, thank you!
- **Set the volume while nothing plays.** "Set the volume to 40 percent" or "two steps quieter" now changes the device
  you speak to when no music plays in the room. While music plays, it is the music, as before. Idea by @gxaris, thank
  you!

## Changes

- **More careful after web pages, mails and calendar events.** Such text can hide instructions meant for Mira. As long
  as it belongs to the conversation, she now asks before critical actions such as locks, and before she remembers
  something, sends a message, reminds someone else or deletes a task. The question names exactly what she would do, and
  your yes counts only for that. She then opens only web addresses that you named, that she found, or that belong to a skill.
  Lights, music and timers work as always.
- **Scripts that need a yes.** The label **"Mira: confirm first"** now works on a script exposed to Assist too. Mira
  also asks when you hand a script a lock or something else that needs a yes.

## Fixes

- **Rules of your own apply again.** Since Home Assistant 2026.10, a rule that names a Home Assistant tool, such as
  `HassTurnOff`, was skipped without a word. If you have such rules, please update.
- **New rules are written again.** "Remember a rule: never open the garage door after 11 pm" ended without a rule,
  because Mira's helper lacked its tools; the helper for recipes had the same fault. A rule "after 11 pm" now holds
  until 6 am instead of midnight, and Mira says so before she saves it. Found by @Wolkiano.
- **New tasks with DeepSeek and similar models** often ended without a proposal. Found by @Wolkiano.
- **"Too little history for routines" although enough days were set.** With some recorder settings Mira counted 0 days.
  She now reads the setting itself, and the message goes after the restart. Needs the Mira service and the integration
  in 0.59.0. Found by @DeepCoreSystem.
- **Mira's page** no longer shows an error or the wrong content when you change tabs while one is loading. Found by
  @LordJsus.
- **Tasks and locks.** A task never switches a lock or the alarm. The check now also catches less common ways to name
  them in a task. Needs the integration 0.59.0.

The Mira service and the integration are released together as 0.59.0 with the same notes; please update both. The
integration still works with the Mira service 0.40.0 or later.
