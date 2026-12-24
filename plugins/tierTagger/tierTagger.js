// A tier bar for Stash's scene, performer and studio lists. It shows while cards are
// selected; clicking a tier adds them to it in Tier Maker. Nothing in Stash is edited.
(function () {
  "use strict";
  const api = window.PluginApi;
  if (!api) return;
  const React = api.React;
  const h = React.createElement;
  const CHUNK = 50;
  const LISTS = { SceneList: "scenes", PerformerList: "performers", StudioList: "studios" };

  async function operation(plugin, args) {
    const response = await fetch(document.querySelector("base")?.href
      ? new URL("graphql", document.querySelector("base").href) : "/graphql", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        query: "mutation($id: ID!, $args: Map!) { runPluginOperation(plugin_id: $id, args: $args) }",
        variables: { id: plugin, args },
      }),
    });
    const reply = await response.json().catch(() => null);
    if (!response.ok || !reply || reply.errors?.length) {
      throw new Error(reply?.errors?.map((e) => e.message).join("; ") || `Stash request failed (${response.status})`);
    }
    const result = reply.data.runPluginOperation;
    if (!result) throw new Error("No answer. Is Tier Maker installed and enabled?");
    return result;
  }

  function summary(name, done) {
    const parts = [];
    if (done.placed.length) parts.push(`${done.placed.length} added to ${name}`);
    if (done.same.length) parts.push(`${done.same.length} already in ${name}`);
    return parts.join(", ");
  }

  function TierBar({ kind, ids, onSelectChange }) {
    const [tiers, setTiers] = React.useState(null);
    const [busy, setBusy] = React.useState("");
    const [message, setMessage] = React.useState("");
    const [error, setError] = React.useState("");
    const [kept, setKept] = React.useState(null);
    const [attempt, setAttempt] = React.useState(0);
    const open = ids.length > 0;

    // Read the tiers each time a selection starts, so renamed tiers show up.
    React.useEffect(() => {
      if (!open) return undefined;
      let current = true;
      setError("");
      setMessage("");
      setKept(null);
      operation("stash-tier-maker", { op: "rankContext", kind, item: ids[0], includeLists: true })
        .then((r) => {
          if (r.error) throw new Error(r.error);
          if (current) setTiers(r.tiers);
        })
        .catch((e) => current && setError(e.message));
      return () => { current = false; };
    }, [open, kind, attempt]);

    // A finished message goes away by itself once nothing is selected.
    React.useEffect(() => {
      if (open || busy || !message) return undefined;
      const timer = setTimeout(() => setMessage(""), 4000);
      return () => clearTimeout(timer);
    }, [open, busy, message]);

    async function place(tier, chosen, move) {
      setError("");
      setKept(null);
      const done = { placed: [], same: [], kept: [] };
      try {
        for (let i = 0; i < chosen.length; i += CHUNK) {
          setBusy(`Adding to ${tier.name}: ${i} of ${chosen.length}`);
          const r = await operation("tierTagger",
            { mode: "place", kind, tier: tier.id, move, ids: chosen.slice(i, i + CHUNK) });
          for (const key of Object.keys(done)) done[key].push(...r[key]);
          if (r.error) throw new Error(r.error);
        }
      } catch (e) {
        setError(e.message);
      }
      // What is left selected is what still needs a decision.
      [...done.placed, ...done.same].forEach((id) => onSelectChange(id, false, false));
      setMessage(summary(tier.name, done));
      if (done.kept.length) setKept({ tier, ids: done.kept });
      setBusy("");
    }

    // Only offer to move cards that are still selected.
    const movable = kept ? kept.ids.filter((id) => ids.includes(id)) : [];
    if (!open && !busy && !message && !error) return null;
    return h("div", { className: "tier-tagger-bar", role: "region", "aria-label": "Add to tier" },
      open && !busy && tiers && h("div", { className: "tier-tagger-tiers" },
        h("span", null, `Add ${ids.length} to tier`),
        tiers.map((tier) => h("button", {
          key: tier.id, type: "button", className: "tier-tagger-tier",
          style: { backgroundColor: tier.color }, onClick: () => place(tier, ids, false),
        }, tier.name))),
      (busy || message) && h("div", { role: "status" }, busy || message),
      !busy && movable.length > 0 && h("div", null,
        `${movable.length} already in another tier `,
        h("button", { type: "button", className: "btn btn-secondary btn-sm", onClick: () => place(kept.tier, movable, true) },
          `Move to ${kept.tier.name}`)),
      error && h("div", { role: "alert", className: "tier-tagger-error" }, error, " ",
        h("button", {
          type: "button", className: "btn btn-link btn-sm",
          onClick: () => { setError(""); if (!tiers) setAttempt(attempt + 1); },
        }, tiers ? "Dismiss" : "Retry")));
  }

  for (const [component, kind] of Object.entries(LISTS)) {
    // Called with the component's arguments followed by what it rendered.
    api.patch.after(component, (...args) => {
      const props = args[0];
      const rendered = args[args.length - 1];
      if (!props?.selectedIds || !props.onSelectChange) return rendered;
      return h(React.Fragment, null, rendered,
        h(TierBar, { key: "tier-tagger", kind, ids: [...props.selectedIds].map(String), onSelectChange: props.onSelectChange }));
    });
  }
})();
