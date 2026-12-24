# Lending models to friends, and using theirs

Each of you runs your own copy, with your own cards, chats, jobs and subscriptions. You lend each other one thing: the local model on your graphics card. A friend's machine appears on your **Remote** card, and yours on theirs.

## What travels and what doesn't

| | |
|---|---|
| Sent to a friend's machine | the prompt of a step: instructions, rules, the task, the parts of files the model asked to see, and the work so far |
| Stays on your computer | your files, commands, chats, cards, keys and subscriptions. The friend's model says what to do, and your computer does it in the sandbox |

- **Their machine sees everything in those prompts.** Every pack and project starts as "my machines only", and you turn on the ones that are OK to share. Your chats (including the Everyone chat and individual card chats) aren't added to them; only the Remote card's own chat goes out. What you ask for in a job does go out, and so do its reports, even if they quote a chat.
- **Only a local model can be shared.** Claude Code, Codex, Antigravity, API keys and OpenRouter can't be turned on for sharing, and the door checks that again each time it's used. Don't put a proxy for a paid account behind a local address: that's the one thing it can't recognize.
- **Their model's answers become commands on your computer.** On those steps the sandbox also has no internet, no home network, no Downloads, and hides files that usually hold secrets, and the git settings of every repo in the folder. In a shared project it can still change the project's files, so look at the changes before you run them, and only add friends you trust.

## Set it up (both of you)

You each need Tailscale, with your own account, and a local model card (called `bob` here).

**1. Turn on sharing**

```
agents share on bob
sudo tailscale serve --bg --tcp=8790 tcp://localhost:8790
```

Never use `tailscale funnel`; that puts it on the public internet.

**2. Share your machine with your friend in Tailscale**

On the [Machines page](https://login.tailscale.com/admin/machines), open the menu next to your computer, choose **Share**, and send your friend the link. They open it and accept.

**3. Limit what they can reach**

Depending on your rules, a friend may be able to reach more on the shared machine than the model. Don't leave that to chance. On the **Access controls** page, look for a rule that allows everything. It looks like this:

```json
{ "src": ["*"], "dst": ["*"], "ip": ["*"] }
```

Replace it with these two: everything for your own devices, and only the model's port for people you've shared with.

```json
{ "src": ["autogroup:member"], "dst": ["*"], "ip": ["*"] },
{ "src": ["autogroup:shared"], "dst": ["*"], "ip": ["tcp:8790"] }
```

If you already share something else with someone, such as a photo server, add its port to the second rule or make a rule for it first. Otherwise they lose it. Then have your friend check that something else on your machine, such as SSH, doesn't answer them.

**4. Swap invites**

```
agents invite sam
```

Send the code privately, because it works like a password. Your friend runs:

```
agents remote add agents1.…
```

**5. Choose what friends' machines may work on**

```
agents pack share coding
agents project share myapp
```

A job goes to friends only if its pack is shared and, when it's in a project, the project is too.

`agents remote` shows the machines, and `agents doctor` checks both directions as far as it can.

## How the work is spread

- The lead cuts big jobs into parts that can run at the same time, one per free machine. That's where more machines help. One step isn't faster with two machines.
- A step goes to the fastest free machine with enough context, and stays there. Moving means the next machine reads the whole conversation again.
- If a machine goes away, the step moves to another one, or comes home to one of your cards, and carries on where it was. The other way round it starts over with the files made so far: what one of your own cards saw while working never goes to a friend's machine.
- A friend's machine gets work after your own free cards. To change that, change the Remote card's priority: `agents set remote priority=5`.

## Whose turn is it?

Yours, always. While one of your cards is using your model, friends' jobs wait or move, and carry on later. Each friend gets one request at a time.

The door only knows about your cards. If you chat with the model directly in LM Studio, a friend's request can get in between.

Closing the model server (for a game, say) makes your machine "off" for friends. `extras/game-guard` does that by itself for LM Studio's Flatpak.

## Stopping

- One friend: `agents uninvite sam`, and remove the share in Tailscale.
- Everyone: `agents share off`, then `sudo tailscale serve --tcp=8790 off`.
- Not using theirs any more: `agents remote remove sam`.

`data/share_log.csv` keeps who used your model, when, for how long and how many tokens. It never holds prompts.
