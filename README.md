<img src="opendive/opendive.svg" width="112" alt="">

# OpenDive

Talk or type, and Claude Code operates your Linux desktop alongside you. Inspired by ChatGPT's Skydive.

It has its own cursor, talks back, draws on your screen, and you can cut in at any time to correct it.

**Ask about something, and it draws on your screen**

![Claude circling and labelling the supports on a 3D model](docs/draws-on-screen.gif)

**It fills in forms with its own cursor**

![Claude filling in the name, description and tags of an online listing](docs/fills-in-forms.gif)

**It works in your apps, like cropping a photo**

![Claude choosing a crop ratio and cropping a photo of a keyboard](docs/edits-photos.gif)

*Done with Claude Sonnet 5.6 on low effort. Real use, sped up 1.5-1.8x with the waiting trimmed.*

> OpenDive is an independent project. It is not made or endorsed by Anthropic or OpenAI. It controls
> your real desktop, so read [Safety](#safety) first.

## Install

You need GNOME on Wayland and the [Claude Code](https://claude.com/claude-code) CLI, logged in. It has
only been used on Ubuntu 26.04 with GNOME 50 and an NVIDIA GPU.

    sudo apt install python3-gi python3-gi-cairo python3-pil gir1.2-gtk-3.0 \
      gir1.2-gst-plugins-base-1.0 gstreamer1.0-pipewire pipewire-bin ffmpeg
    git clone https://github.com/zjs81/OpenDive.git
    cd OpenDive
    ./opendive.sh

Voice also needs [uv](https://docs.astral.sh/uv/). Optional extras:

    ./opendive.sh install-hotkey   # Ctrl+Alt+Space (--key '<Super>j' to change)
    ./opendive.sh install-app      # add it to your app list (remove-app to undo)

The first time it needs the screen, GNOME asks for permission. Pick a monitor and switch on
**Allow Remote Interaction**. The choice is remembered.

## Using it

- Type a request, or click **Mic** and just talk. The mic stays open until you click it again, and
  anything it hears becomes a request. Claude talks back while the mic is on.
- Cut in whenever you like: "no, the other one", "also add the date", "what does that say?".
  It stops mid-action, listens, and carries on with what you said in mind. It also holds still
  while you are speaking or typing in the bar.
- Claude has its own teal cursor. Your mouse stays yours. The keyboard is shared, though: typing
  goes to whichever window is focused, so avoid switching windows while it types.
- It can draw on the screen: "circle the save button", "write the steps next to the form".
  Click the X by a drawing to remove everything drawn.
- To stop: say "stop", press **Stop**, press Esc in the bar, or use GNOME's sharing indicator.
- **More** has the model, effort and talk back. Everything else is in **More > Settings**: voice
  model and voice, microphone, speaker, speech recognition, language, shortcut and so on. Changes
  apply straight away and are remembered.

Claude's cursor works by touch. For the scroll wheel, and the few things touch can't do, it borrows your
mouse for a moment and puts it back.

## Safety

- Claude is instructed to ask before sending, buying, deleting, installing or changing accounts.
  That relies on the model's judgement; it is not enforced by code. Watch it on anything important.
- Starting a background coding agent always asks, and that is enforced. Those agents run with
  `--permission-mode acceptEdits`.
- A screenshot of the monitor you share goes to Anthropic with every message and after every action,
  through your Claude Code login. Anything visible is included. It counts toward your usage: a short
  test with Sonnet came to 1-2 cents per request at API prices.
- Audio stays on this machine. OpenDive saves neither audio nor screenshots.
- The mic hears everyone in the room, and anything it hears becomes a request.

## Settings

**More > Settings** covers everything. The choices are kept in `~/.config/opendive/config.json`, which
also accepts values the window doesn't list, such as a full Claude model id or another Kokoro voice.

Whisper and Kokoro run on an NVIDIA GPU while the mic is on, and Pocket TTS runs on either the GPU or
the CPU. If the GPU can't be used they fall back to the CPU and the bar says so. Only one voice model is
loaded at a time. The first use downloads several GB of models and GPU libraries.

## Limits

One monitor at a time. The voices speak English only. GNOME only, because it relies on GNOME's desktop
portal and input services.

## Development

    python3 -m unittest discover -s tests -t .

## License

[MIT](LICENSE) for the code. Voices and models have their own terms: see [NOTICE.md](NOTICE.md).
