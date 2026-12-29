// A tier bar for Stash's scene, performer and studio lists. It shows while cards are
// selected; clicking a tier adds them to it in Tier Maker. Also a page, under Settings >
// Tools, that moves performers whose HotOrNot rating left their tier. Nothing in Stash
// is edited.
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

  // --- Sync from HotOrNot ------------------------------------------------

  const SYNC_PATH = "/plugins/tier-tagger-sync";

  function NumberField({ label, value, set }) {
    return h("label", { className: "tier-tagger-field" }, label,
      h("input", {
        type: "number", min: 1, max: 999, value, className: "form-control",
        onChange: (e) => set(e.target.value),
      }));
  }

  function SyncPage() {
    const { Link } = api.libraries.ReactRouterDOM;
    const [rows, setRows] = React.useState(null);
    const [disordered, setDisordered] = React.useState(0);
    const [skipped, setSkipped] = React.useState(() => new Set());
    const [battles, setBattles] = React.useState("3");
    const [points, setPoints] = React.useState("2");
    const [unbattled, setUnbattled] = React.useState(false);
    const [busy, setBusy] = React.useState("");
    const [message, setMessage] = React.useState("");
    const [error, setError] = React.useState("");

    async function load() {
      setBusy("Comparing ratings with tiers…");
      try {
        const r = await operation("tierTagger", { mode: "sync_preview" });
        if (r.error) throw new Error(r.error);
        setRows(r.rows);
        setDisordered(r.disordered);
        setSkipped(new Set());
      } catch (e) {
        setError(e.message);
      }
      setBusy("");
    }
    React.useEffect(() => { load(); }, []);

    // The limits are there for swings in battle ratings, so they only apply to those.
    const battled = (rows || []).filter((r) => r.battles);
    const fought = battled.filter((r) => r.battles >= (Number(battles) || 1) && r.past >= (Number(points) || 1));
    const others = rows ? rows.length - battled.length : 0;
    const shown = (rows || []).filter((r) => (r.battles ? fought.includes(r) : unbattled));
    const chosen = shown.filter((r) => !skipped.has(r.id));

    function toggle(ids, on) {
      const next = new Set(skipped);
      ids.forEach((id) => (on ? next.delete(id) : next.add(id)));
      setSkipped(next);
    }

    async function move() {
      setError("");
      setMessage("");
      let moved = 0;
      let failure = "";
      try {
        for (let i = 0; i < chosen.length; i += CHUNK) {
          setBusy(`Moving: ${i} of ${chosen.length}`);
          const r = await operation("tierTagger", { mode: "sync", ids: chosen.slice(i, i + CHUNK).map((x) => x.id) });
          moved += r.placed.length;
          if (r.error) throw new Error(r.error);
        }
      } catch (e) {
        failure = e.message;
      }
      setMessage(`${moved} moved to a new tier.`);
      await load();
      if (failure) setError(failure);
    }

    async function order() {
      setError("");
      setMessage("");
      let moved = 0;
      let left = disordered;
      let failure = "";
      try {
        while (left) {
          setBusy(`Putting tiers in rating order: ${left} to go`);
          const r = await operation("tierTagger", { mode: "order" });
          moved += r.moved || 0;
          if (r.error) throw new Error(r.error);
          left = r.left;
        }
      } catch (e) {
        failure = e.message;
      }
      setMessage(`${moved} moved within their tier.`);
      await load();
      if (failure) setError(failure);
    }

    const hidden = battled.length - fought.length;
    return h("div", { className: "tier-tagger-sync container" },
      h("h2", null, "Sync tiers from HotOrNot"),
      h("p", null, "Performers whose rating is outside the range of their Tier Maker tier. ",
        "Moving changes the tier only, not the rating. They are placed by rating within the new tier."),
      h("div", { className: "tier-tagger-controls" },
        h(NumberField, { label: "Total battles, at least", value: battles, set: setBattles }),
        h(NumberField, { label: "Points outside the tier, at least (2 = 0.2)", value: points, set: setPoints }),
        h("button", { type: "button", className: "btn btn-secondary", disabled: !!busy, onClick: () => { setError(""); setMessage(""); load(); } }, "Refresh"),
        h("button", { type: "button", className: "btn btn-primary", disabled: !!busy || !chosen.length, onClick: move },
          `Move ${chosen.length}`)),
      h("label", { className: "tier-tagger-check" },
        h("input", { type: "checkbox", checked: unbattled, disabled: !!busy, onChange: (e) => setUnbattled(e.target.checked) }),
        `Include performers with no battles${rows ? ` (${others})` : ""}, for example after changing tier cutoffs`),
      rows && disordered > 0 && h("div", { className: "tier-tagger-controls" },
        h("button", { type: "button", className: "btn btn-secondary", disabled: !!busy, onClick: order }, "Put tiers in rating order"),
        h("span", null, `Out of rating order within their tier: ${disordered}. This replaces any order you made by hand.`)),
      h("div", { role: "status" }, busy || message),
      error && h("div", { role: "alert", className: "tier-tagger-error" }, error),
      rows && !busy && !shown.length && h("p", null, "Nobody to move."),
      hidden > 0 && h("p", null, `${hidden} more left out by the limits above.`),
      shown.length > 0 && h("div", { className: "tier-tagger-scroll" }, h("table", { className: "table" },
        h("thead", null, h("tr", null,
          h("th", null, h("input", {
            type: "checkbox", "aria-label": "Select all", checked: chosen.length === shown.length, disabled: !!busy,
            onChange: (e) => toggle(shown.map((r) => r.id), e.target.checked),
          })),
          ["Performer", "Tier", "Rating", "Battles", "Last battle"].map((t) => h("th", { key: t }, t)))),
        h("tbody", null, shown.map((r) => h("tr", { key: r.id },
          h("td", null, h("input", {
            type: "checkbox", "aria-label": `Move ${r.name}`, checked: !skipped.has(r.id), disabled: !!busy,
            onChange: (e) => toggle([r.id], e.target.checked),
          })),
          h("td", null, h(Link, { to: `/performers/${r.id}` }, r.name), r.disambiguation && ` (${r.disambiguation})`),
          h("td", null, `${r.from} → ${r.to}`),
          h("td", null, (r.rating / 10).toFixed(1)),
          h("td", null, r.battles),
          h("td", null, r.last ? new Date(r.last).toLocaleDateString() : "")))))));
  }

  // Settings > Tools has two sections; the first one holds the GraphQL playground link.
  function hasPlayground(node) {
    if (Array.isArray(node)) return node.some(hasPlayground);
    if (!node?.props) return false;
    return node.props.href === "/playground" || hasPlayground(node.props.heading) || hasPlayground(node.props.children);
  }

  api.register.route(SYNC_PATH, SyncPage);
  api.patch.after("SettingsToolsSection", (...args) => {
    const rendered = args[args.length - 1];
    if (!hasPlayground(args[0]?.children)) return rendered;
    const { Link } = api.libraries.ReactRouterDOM;
    return h(React.Fragment, null, rendered,
      h(api.components.Setting, {
        key: "tier-tagger-sync",
        heading: h(Link, { to: SYNC_PATH }, h("button", { type: "button", className: "btn btn-primary" }, "Sync tiers from HotOrNot")),
      }));
  });

  // --- The tier bar ------------------------------------------------------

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
