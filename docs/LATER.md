# Decisions, and what might change

> For the Python version. What the Rust version can't do yet is in [its README](../rust/README.md#not-there-yet).

**Tailscale for now, NetBird if this becomes a business.** Tailscale's free plan is for non-commercial use. If any of this is used for paid work between people, move to [NetBird](https://netbird.io) (open source, and you can host all of it) or a paid Tailscale plan. Nothing in the code depends on Tailscale except `address()` in `core/door.py`, which looks up this computer's name. An invite works with any address: `agents invite sam --address my-pc.example`.

With NetBird everyone joins one network instead of sharing single machines, so its access rules must allow only the model's port between people.

**Whole steps are shared out, not pieces of a model.** Splitting one model over several computers is possible, but it's slower than a machine that can hold the model, and much slower over the internet. It only makes sense for a model that fits on none of the machines, over a network cable.

**The lead only writes a plan.** The engine checks it and runs it. That's what lets any model lead, and it keeps a lead from doing anything the engine doesn't allow.

**Not done yet**

- Only Linux. The sandbox and the background service would need a different version for macOS and Windows.
- Claude Code cards aren't in the sandbox.
- If the lead runs out of usage, new requests wait until it's back, or until you give another card the role.
- A job can't be started on a schedule.
