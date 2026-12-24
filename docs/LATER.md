# Decisions, and what might change

**Sharing models with other people comes next.** Each member's computer has its own key, and a signed list of members says who may take part. Only models on your own hardware can be shared, never a subscription or a paid API. Another member's model will work like your own: it says what to do, and your computer does it, in the sandbox. Its owner can see everything it's sent, so projects will start as private.

**Tailscale first, NetBird if this becomes a business.** Tailscale's free plan is for non-commercial use. If any of this is used for paid work between people, move to [NetBird](https://netbird.io) (open source, and you can host all of it) or a paid Tailscale plan.

**Whole steps are shared out, not pieces of a model.** Splitting one model over several computers is possible, but it's slower than a machine that can hold the model, and much slower over the internet.

**The lead only writes a plan.** bobs checks it and runs it. That's what lets any model lead a job.

**Few outside libraries.** Those there are come with the repo, so building works offline.

What's missing today is in the [Rust README](../rust/README.md#not-there-yet).
