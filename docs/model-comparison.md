# qwen3-8b against Qwen3.5 35B A3B

Measured on the Mac (M5 Max) on 19 December 2026, against the pretend home. Each model
was loaded with 16,384 tokens of context, as Hobo loads its own.

"Master" below is master as it was then, with qwen3-8b; "branch" is the trial branch
`try/qwen3.5-35b-a3b`, since removed. Its code fixes are now on master and on
`feature/hobo-pc-qwen-8b`. Its model and its tool wording for the 35B are on master
only.

## The commands: `hobo-eval`, 121 cases

| Setup | Correct | To tool call | Full turn |
|---|---|---|---|
| master, qwen3-8b | 120, 120, 120, 120 | 410 ms | 690 ms |
| master, 35B GGUF, untuned | 113, 113 | 750 ms | 970 ms |
| branch, 35B GGUF | 121, 121, 121, 121 | 750–885 ms | 960–1,110 ms |
| branch, 35B MLX, thinking (as downloaded) | 119, 119 | 1,070 ms | 1,475 ms |
| **branch, 35B MLX, no thinking** | **119, 119** | **490 ms** | **643 ms** |
| branch, qwen3-8b | 117, 117 | 412 ms | 690 ms |
| master + the branch's code fixes only, qwen3-8b | 120, 120 | 420 ms | 700 ms |

Rude mode, one run each: master with qwen3-8b got 120, at 447 ms to the tool call and
1,169 ms for the whole turn. The branch with the MLX build got 119, at 486 ms and 973 ms.

- **The 8B's one failure** is "turn on the kitchen lights and tell me the weather": it
  promises the weather and does not give it. The 35B does both, in every run, on master
  and on the branch.
- **The MLX build's two failures** are milder:
  - "Make it recurring" is done as a cancel and a new daily alarm. It ends right, but the
    eval counts the extra call.
  - "Start a recurring alarm … then start the bedroom lights" sets the alarm with the
    lights as its command, and also turns them on at once.
- **The MLX build ignores `reasoning_effort: "none"`.** It wrote 250–780 characters of
  hidden reasoning before each call. Neither `chat_template_kwargs` nor `enable_thinking`
  turned that off. Defaulting `enable_thinking` to false at the top of its
  `chat_template.jinja` did. That line is in LM Studio's copy, and the original is kept
  beside it as `chat_template.jinja.orig`.

## Why the GGUF build is slower: the prompt cache

Time to the first token, with Hobo's prompt and tools sent again and again:

| Model | First request | Each request after it |
|---|---|---|
| qwen3-8b, GGUF | 193 ms | ~150 ms |
| 35B, GGUF | 1,927 ms | ~450 ms |
| 35B, MLX | 1,038 ms | ~140 ms |

With a short prompt, all three take about 145 ms. Qwen3.5 mixes two kinds of attention,
and llama.cpp reuses only part of its cache of the prompt for such a model. MLX reuses
all of it. On the PC there is no MLX, so the GGUF numbers are the ones that apply there.

## Looking: four public photos, nine questions, pictures sized as the camera makes them

| Model | First word | Whole answer | Mistakes |
|---|---|---|---|
| qwen3.5-9b (today) | 0.92 s | 1.20 s | read 5 of 11 items on a list; counted 12 items |
| 35B, GGUF | 0.71 s | 1.01 s | counted 5 people of 6; counted 12 items |
| **35B, MLX** | **0.27 s** | **0.42 s** | counted 12 items |

All three got the painting, the fireplace's colour, the empty kitchen and the newspaper
right. Both 35B builds read the whole German shopping list, with translations. So on
the branch the one model both talks and looks (`[vision] model`).

## Outside the eval

Two runs each. The two setups match on most of these:

- The garage, "in ten seconds, turn on the lights", and the weather and the time asked
  in one conversation were fine for both.
- Music for a mood ("something calm for dinner") failed for both. The pretend Spotify
  has no such playlists.
- Knowledge questions, with the real Wikipedia lookup: both got all six right. The 35B
  looks up everything, even "the capital of Australia", which costs it about a second
  there. Its answers come from the source: the 8B said "approximately 10.6 million",
  the 35B "10,605,500 at the end of 2025".
- The time: the 35B said "3:55 PM" at 03:55, even when the tool added "at night". The
  tool now ends with "Say the time as written", and both models say "03:58".

## What the branch changed

**Code that corrects what the model passes on.** This helps any model: with only these,
qwen3-8b still gets 120.

1. "Remind me … to take out the trash", passed as a timer's name, is a reminder.
2. An alarm's name made only of its days ("weekend alarm", not said by the user) is no
   name.
3. When the model's name fits several timers ("alarm"), cancelling takes the one the
   user's own words point to ("the 8 o'clock alarm").
4. "Playlist" is no part of a name: "playlist music", "music playlist" and "list music".
   A saved name that has the word in it is kept.
5. "Free Bird by Lynyrd Skynyrd" is the song by that artist. Searched for whole, it went
   on to the playlists, and anyone's with those words could have played.
6. `get_time` ends with "Say the time as written."

**Wording for the 35B.** These cost qwen3-8b three commands, so they are on master and
not on `feature/hobo-pc-qwen-8b`:

7. The play tool's description: "'the music playlist' is name='music'".
8. `set_timer`'s `command`: "'An alarm for 7 and turn on the lights' is one call".

**Config.** Both `[llm] model` and `[vision] model` are the MLX build. LM Studio named it
`mlx-community/qwen3.5-35b-a3b` while the GGUF was downloaded too, and
`qwen3.5-35b-a3b` once that was deleted.

## Memory

- **qwen3-8b** (~6.4 GiB at 16k) plus qwen3.5-9b (~6.5 GB) is about 13 GB.
- **The 35B:** one model in both roles, about 20 GB as MLX or 21.7 GiB as GGUF.
  - On the Mac (128 GB) that is no concern.
  - On the PC's 16 GB card it does not fit, so part of it would run from ordinary
    memory. As a mixture of experts, it may cope with that better than a dense model,
    but it needs measuring there. The PC would also get the GGUF's slower cache.

## Measuring again

Load the model as Hobo would, `lms load <key> -c 16384`, and run
`uv run hobo-eval --model <key>` at least twice, as the score moves by a command from
run to run. `--rude` for rude mode. Of the models above, only the MLX 35B and the ones
on `feature/hobo-pc-qwen-8b` are still downloaded.
