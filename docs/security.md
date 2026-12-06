# Input injection, privilege, and trust boundaries

pyguitest drives a desktop by injecting real input and reading the
accessibility tree — the same powers a piece of malware would want. This
page is for the security-conscious adopter deciding whether to put it on a
developer's machine, in a CI image, or on a shared host: what privilege each
path demands, what it can reach once it has it, and what a recording can
contain. It is the trust-boundary companion to [input.md](input.md), which
covers how to *set up* each path; the facts here are drawn from the backends
themselves, and [validation.md](validation.md) records what has actually been
run where.

- [What injection is, and is not](#what-injection-is-and-is-not)
- [The Linux paths, weakest boundary first](#the-linux-paths-weakest-boundary-first)
- [Windows and macOS](#windows-and-macos)
- [Reading is a capability too](#reading-is-a-capability-too)
- [Recordings are sensitive artifacts](#recordings-are-sensitive-artifacts)
- [A posture that holds](#a-posture-that-holds)

## What injection is, and is not

Every input backend that injects synthesizes events that an ordinary
application handles exactly as it would a human at the keyboard and mouse —
that is the whole point of the mechanism. (One backend receives instead:
`inputcapture`, covered below.) Some platforms do mark injected events for code that
specifically inspects them (Windows sets `LLKHF_INJECTED` for a low-level
keyboard hook, for instance), but nothing an application does in its normal
event handling tells them apart, and detection is not the security boundary
in any case. The question that matters is "who is allowed to inject, and what
can they reach once they are", and the answer differs sharply by path.
pyguitest composes a backend from what the session already grants *without
prompting*, and never escalates to a privilege it has not been given. That
is not the same as always minimizing reach: because the consent-gated
backends (libei, portal) are opt-in — a dialog would block an unattended run
— a plain `connect()` prefers whichever keymap-safe transport the session
already has (`wdotool`, itself a libei client under the RemoteDesktop
portal, then `wtype`, or `xdotool` on X11) and falls back to in-process
uinput, the broadest-reaching path, when none is installed;
`backend.providers()` reports which you got. Choosing the narrower,
consent-gated path is a decision you make by naming it, covered below.

## The Linux paths, weakest boundary first

**uinput injects *below* the compositor, onto the real seat.** The events
enter the kernel input layer as though a physical device produced them, and
the compositor then applies the session's active keymap to them. That gives
it the widest reach of any path: the input goes to whatever window currently
has focus and to every consumer on that seat, with no per-application
scoping and no way to confine it to the window under test. It needs write
access to `/dev/uinput` — normally the `input` group, root-only by default
(see [input.md](input.md#uinput-devuinput-permissions)) — and that access is
a blunt boundary. A uinput device is not bound to the session that created
it: a newly created one carries no seat assignment, so logind and libinput
default it to `seat0`, the active local seat. On a single-user machine that
is the user's own session; on a shared or multi-user host it is whoever
currently holds `seat0`, so a user who can write `/dev/uinput` can inject
into another user's active session. Treat membership of `input` as "can
drive the active local seat", grant it per-user rather than system-wide, and
be wary of handing it out on a multi-user host. Typing here is also
*keymap-unsafe* — the layout is the session's, not the client's — so a script
that types secrets through uinput depends on the active layout being what it
expected.

**XTEST (the x11 backend) injects into the X display, which has no
inter-client isolation at all.** This is a property of X11, not of
pyguitest: any client connected to an X display can both synthesize input
into every other client and passively record every keystroke, by design.
Access to the display *is* the boundary, and it is all-or-nothing — there is
no "inject into this one window" on X11. The practical consequence is the
familiar one: anything that can set `DISPLAY` and open the server already has
total input control, so an X session is only as isolated as its display
access.

**libei (the eiinput backend) is consent-gated and keymap-safe.** It
negotiates through the RemoteDesktop portal, so the compositor — not
pyguitest — decides whether to allow it, and the user sees a consent dialog
the first time. In return the compositor hands the client its own XKB keymap,
so typing is a lookup rather than a guess
([input.md](input.md#eiinput-keymap-safe-input-over-libei)). It is the path
that respects the compositor's trust model rather than going under it — but
it is **opt-in**: a plain `connect()` does not choose it, because
constructing it can raise a consent dialog that would block an unattended
run, so pyguitest composes uinput instead unless you ask for libei by name
(`connect(backend="eiinput")`). Reach for it deliberately where the consent
boundary is the property you want. Consent can be made to persist across runs
via a restore token; that convenience is also a standing grant, so revoke it
(through the desktop's app-permissions UI) when a machine's role changes.

**The RemoteDesktop portal (the portal backend) is the same consent model
without libei** — unprivileged, cross-desktop, no `/dev/uinput`, every
session prompting unless a persist mode is chosen, and opt-in the same way
(selected by name, never by a plain `connect()`). Its `persist_mode` and
restore-token handling are the one place consent is deliberately remembered;
`PERSIST_UNTIL_REVOKED` keeps the grant until the user takes it back, so it
is the setting to understand before enabling it on a shared machine
([input.md](input.md#portal-input-through-xdg-desktop-portal)).

**`inputcapture` receives rather than injects, and is consent-gated and
opt-in.** `Capability.INPUT_CAPTURE` negotiates the InputCapture portal, so
the compositor decides; while one activation is live, the devices it chose
to divert stop reaching the desktop until
`wait_for_pointer_activation()` reads the answer and the activation is
released. It is never composed by a plain `connect()` —
`connect(backend="inputcapture")` is how you ask — and what it hands back is
a pointer position, not keystrokes.

## Windows and macOS

**Windows `SendInput` runs as the user, on the interactive desktop, and User
Interface Privilege Isolation is the boundary.** An unelevated process cannot
inject into a higher-integrity (elevated) window: UIPI drops the events, and
`SendInput` cannot report that it did — neither its return value nor
`GetLastError` identifies a UIPI block, so a blocked injection is
indistinguishable from a delivered one. pyguitest does not paper over this;
it withholds `INPUT_SYNC` on Windows precisely because that return value is
no acknowledgement that anything received the input, so it refuses to claim
one it cannot make. The security reading is the reassuring direction: a test running
as an ordinary user cannot reach an elevated application, and should not be
run elevated to try.

**macOS `CGEventPost` needs the PostEvent TCC grant, per application.** The
grant is filed under Accessibility in System Settings but is specifically
`kTCCServicePostEvent`, and the backend preflights exactly that rather than
assuming the broader Accessibility privilege implies it. The boundary is
Apple's per-app consent: the specific binary running pyguitest (the terminal,
the IDE, the CI agent) must be granted it, and that grant is visible and
revocable in System Settings. One catch over SSH, where much test driving
happens: TCC attributes the grant to the process that spawned the run, and an
SSH session's is the SSH service (commonly surfaced as `sshd-keygen-wrapper`),
not the terminal you granted — so an SSH-launched run can stay blocked even
with the terminal authorized, and the grant has to be given to whatever TCC
actually names. Reading the pointer position needs no grant; only posting
does.

## Reading is a capability too

Injection is the loud half; the accessibility tree is the quiet one. AT-SPI
is a D-Bus protocol — applications register their trees on the accessibility
bus — so any client that can reach that bus can read other applications'
exported trees, text fields included. This is independent of the display
server: it holds on a native Wayland session exactly as on X11, because the
bus, not the compositor, is what exposes the tree. What Wayland narrows is
different, and narrower than it may seem — a client is not told where other
windows sit on screen, so element *geometry* is withheld by default
(`ELEMENT_GEOMETRY`), not the tree's *contents*. (That withholding lifts when
something can supply the missing window positions — the GNOME Shell extension
does, and then geometry is answered even on Wayland.) The boundary for
reading is
access to the accessibility bus; treat reaching it as the ability to read
every registered application's UI.

## Recordings are sensitive artifacts

pyguitest-recorder captures a live session, and a recording is exactly what it
sounds like: everything typed while it ran, in plaintext, from every window
the capture backend could see — not only the application under test. The
recorder prints a warning before it starts for this reason, and names at
save time what the file holds. Two consequences worth stating plainly:

- A recording made while a password manager, a terminal, or a chat window was
  in focus has those keystrokes in it. Trim with `--regenerate ... --to
  <seconds>` or redact sensitive fields; do not commit a raw session file
  without reading what is in it.
- Stop a recording the moment the work is done. A recording left open keeps
  capturing the desktop, and the longer it runs the more it holds.

## A posture that holds

- **Least privilege per path.** Grant `input`-group or TCC access to the
  specific user or binary that needs it, not broadly, and where a session
  will allow them, select the consent-gated paths (libei, portal) by name
  rather than leaning on the default in-process one.
- **Do not run as root, and do not run elevated.** It rarely helps —
  running under `sudo` loses the session's `DISPLAY`/`WAYLAND_DISPLAY` and
  bus address — and it removes the very boundaries (UIPI, the seat, TCC) that
  keep a test confined to what it should touch.
- **Scope CI images.** A CI runner that injects input is a machine that can
  drive its own desktop; keep it single-purpose and disposable rather than
  shared.
- **Revoke standing consent when a role changes.** Persisted portal tokens
  and granted TCC permissions outlive the run that created them; clear them
  when a machine stops being a test host.
- **Treat recordings as secrets** until you have read and trimmed them.
