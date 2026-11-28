// Candidate join page. Served from /join/assets/join.js under a CSP that allows only this
// file and the pinned livekit-client from jsDelivr, so nothing here may be inlined.
(function () {
  const token = decodeURIComponent(location.pathname.split("/").filter(Boolean).pop() || "");
  const api = (path, opts) => fetch("/public/invites/" + encodeURIComponent(token) + path, opts);
  const $ = (id) => document.getElementById(id);
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const sections = ["loading", "problem", "lobby", "call", "ended"];
  const show = (id) => sections.forEach((s) => ($(s).hidden = s !== id));

  let room = null;
  let leaving = false;

  function problem(status, detail) {
    const copy = {
      404: ["This link isn't valid", "Please check you opened the full link from your email."],
      409: ["This call has already finished", "Thanks for your time. The hiring team will be in touch."],
      410: ["This link has expired", "The invite is no longer valid. The hiring team may send you a new one."],
      503: ["This screening isn't available yet", "The voice service isn't set up on this server. Please try the link again later."],
    }[status] || ["Something went wrong", detail || "Please try again in a few minutes."];
    $("problem-title").textContent = copy[0];
    $("problem-text").textContent = copy[1];
    show("problem");
  }

  async function load() {
    let res;
    try { res = await api(""); } catch (e) { return problem(0); }
    if (!res.ok) return problem(res.status);
    const invite = await res.json();
    if (invite.state === "finished") return ended(invite);

    $("company").textContent = invite.company_name;
    $("call-company").textContent = invite.company_name;
    $("headline").textContent = "Hi " + invite.candidate_first_name + ", ready for your " + invite.job_title + " screening?";
    $("minutes").textContent = invite.max_minutes;
    if (invite.expires_at) {
      $("expiry").textContent = "This link works until " +
        new Date(invite.expires_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) + ".";
    }
    if (invite.state === "in_progress") $("join-btn").textContent = "Rejoin the call";
    $("forwarded").hidden = !invite.forwarded;
    show("lobby");
  }

  async function join() {
    $("join-btn").disabled = true;
    $("join-error").hidden = true;
    try {
      const res = await api("/join", { method: "POST" });
      if (!res.ok) {
        if ([404, 409, 410].includes(res.status)) return problem(res.status);
        throw new Error((await res.json().catch(() => ({}))).detail || "Could not start the call.");
      }
      const creds = await res.json();
      await connect(creds);
    } catch (e) {
      $("join-error").textContent = e.message || "Could not start the call. Please try again.";
      $("join-error").hidden = false;
      $("join-btn").disabled = false;
      if (room) { room.disconnect(); room = null; }
      show("lobby");
    }
  }

  async function connect(creds) {
    const { Room, RoomEvent, Track } = LivekitClient;
    room = new Room({ adaptiveStream: true, dynacast: true });
    show("call");

    room.on(RoomEvent.TrackSubscribed, (track) => {
      if (track.kind === Track.Kind.Audio) {
        const el = track.attach();
        el.hidden = true;
        document.body.appendChild(el);
      }
    });
    room.on(RoomEvent.TrackUnsubscribed, (track) => track.detach().forEach((el) => el.remove()));
    room.on(RoomEvent.ParticipantConnected, () => {
      $("orb").classList.add("live");
      $("call-status").textContent = "Connected";
      $("call-hint").textContent = "Speak naturally. The assistant will wait for you to finish.";
    });
    room.on(RoomEvent.ActiveSpeakersChanged, (speakers) => {
      const agentSpeaking = speakers.some((p) => p.identity !== room.localParticipant.identity);
      $("orb").classList.toggle("speaking", agentSpeaking);
    });
    room.on(RoomEvent.ParticipantDisconnected, () => finish());
    room.on(RoomEvent.Disconnected, () => finish());

    await room.connect(creds.livekit_url, creds.token);
    await room.localParticipant.setMicrophoneEnabled(true);
    $("call-status").textContent = room.remoteParticipants.size ? "Connected" : "Waiting for the assistant…";
    if (room.remoteParticipants.size) $("orb").classList.add("live");
  }

  // The agent reports how the call ended a moment after it leaves; ask until we know.
  async function outcome() {
    for (let i = 0; i < 10; i += 1) {
      await sleep(i === 0 ? 1500 : 2000);
      try {
        const res = await api("");
        if (res.status === 410) return { state: "expired" };
        if (!res.ok) continue;
        const invite = await res.json();
        if (invite.state !== "in_progress") return invite;
      } catch (e) { /* keep asking */ }
    }
    return null;
  }

  function ended(invite) {
    const fmt = (iso) => new Date(iso).toLocaleString(undefined, { weekday: "long", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
    let title = "Thanks, the call has ended";
    let text = "The hiring team will be in touch. You can close this tab.";
    let rejoin = false;

    if (invite && invite.state === "finished" && invite.outcome === "completed") {
      title = "Thanks, you're all done";
      text = "The hiring team will review the conversation and follow up with you. You can close this tab.";
    } else if (invite && invite.state === "finished" && invite.outcome === "callback_requested") {
      title = "Talk soon";
      text = invite.callback_at
        ? "You asked us to call back. We'll email you a fresh link around " + fmt(invite.callback_at) +
          ". This link will take you there too."
        : "You asked us to call back. We'll email you a fresh link. This link will take you there too.";
    } else if (invite && invite.state === "ready") {
      title = "The call ended early";
      text = "It looks like the call didn't finish. You can start it again now, or use the link in your newest email later.";
      rejoin = true;
    }

    $("ended-title").textContent = title;
    $("ended-text").textContent = text;
    $("ended-actions").hidden = !rejoin;
    show("ended");
  }

  async function finish() {
    if (leaving) return;
    leaving = true;
    if (room) room.disconnect();
    $("ended-title").textContent = "The call has ended";
    $("ended-text").textContent = "One moment…";
    $("ended-actions").hidden = true;
    show("ended");
    ended(await outcome());
  }

  $("join-btn").addEventListener("click", join);
  $("rejoin-btn").addEventListener("click", () => location.reload());
  $("leave-btn").addEventListener("click", () => {
    if (confirm("Leave the call? You may not be able to rejoin once the assistant ends the call.")) finish();
  });
  $("mute-btn").addEventListener("click", async () => {
    if (!room) return;
    const enabled = room.localParticipant.isMicrophoneEnabled;
    await room.localParticipant.setMicrophoneEnabled(!enabled);
    $("mute-btn").textContent = enabled ? "Unmute" : "Mute";
  });

  load();
})();
