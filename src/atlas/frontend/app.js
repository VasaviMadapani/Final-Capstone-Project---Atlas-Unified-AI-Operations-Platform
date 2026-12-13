(() => {
  const state = {
    view: "overview",
    ticketId: null,
    workflows: [],
    selectedWorkflowId: "support-refund-review",
    editorWorkflowId: null,
    workflowWebhookSecret: null,
    workflowSecretId: null,
    toastTimer: null,
  };
  const tokenInput = document.getElementById("admin-token");
  const savedToken = localStorage.getItem("atlas.adminToken");
  if (savedToken) tokenInput.value = savedToken;
  tokenInput.addEventListener("change", () => {
    localStorage.setItem("atlas.adminToken", tokenInput.value.trim());
    refreshCurrentView().catch(showError);
  });

  const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
  const money = (value) => `$${Number(value || 0).toFixed(4)}`;
  const shortId = (value) => String(value || "—").length > 18 ? `${String(value).slice(0, 9)}…${String(value).slice(-5)}` : String(value || "—");
  const date = (value) => value ? new Date(value).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—";

  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    headers.set("Authorization", `Bearer ${tokenInput.value.trim()}`);
    if (options.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
    const response = await fetch(path, { ...options, headers });
    const type = response.headers.get("content-type") || "";
    const payload = type.includes("application/json") ? await response.json() : await response.text();
    if (!response.ok) {
      const detail = payload && payload.detail;
      const message = typeof detail === "string" ? detail : detail?.code || response.statusText;
      throw new Error(`${response.status}: ${message}`);
    }
    return payload;
  }

  function toast(message, error = false) {
    const element = document.getElementById("toast");
    element.textContent = message;
    element.style.background = error ? "#8f3d40" : "#202a3d";
    element.classList.add("visible");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => element.classList.remove("visible"), 3200);
  }

  function showError(error) {
    toast(error?.message || "The request could not be completed.", true);
  }

  function badge(status) {
    const safe = escapeHtml(String(status || "unknown").toLowerCase().replace(/[^a-z0-9_-]/g, ""));
    return `<span class="state-pill ${safe}">${escapeHtml(status || "unknown")}</span>`;
  }

  function setView(name) {
    state.view = name;
    document.querySelectorAll(".nav-item").forEach((item) => item.classList.toggle("active", item.dataset.view === name));
    document.querySelectorAll(".view").forEach((view) => view.classList.toggle("active", view.id === `view-${name}`));
    const labels = { overview: "Overview", support: "Support desk", workflows: "Workflows", gateway: "LLM gateway" };
    document.getElementById("breadcrumb-current").textContent = labels[name] || "Overview";
    refreshCurrentView().catch(showError);
  }

  async function refreshCurrentView() {
    if (state.view === "overview") await loadOverview();
    if (state.view === "support") await loadSupport();
    if (state.view === "workflows") await loadWorkflows();
    if (state.view === "gateway") await loadGateway();
  }

  async function loadOverview() {
    const data = await api("/api/overview");
    const totals = data.gateway.totals;
    document.getElementById("metric-requests").textContent = totals.requests.toLocaleString();
    document.getElementById("metric-cache").textContent = `${totals.cache_hits} cache hits · ${totals.average_latency_ms} ms avg`;
    document.getElementById("metric-cost").textContent = money(totals.cost_usd);
    document.getElementById("metric-tickets").textContent = data.support.counts.open.toLocaleString();
    document.getElementById("metric-escalations").textContent = `${data.support.counts.escalated} escalated for review`;
    const runTotal = Object.values(data.workflows.runs_by_state).reduce((sum, item) => sum + item, 0);
    document.getElementById("metric-runs").textContent = runTotal.toLocaleString();
    document.getElementById("metric-run-state").textContent = `${data.workflows.runs_by_state.waiting_approval || 0} waiting for approval`;
    document.getElementById("nav-ticket-count").textContent = data.support.counts.open;
    document.getElementById("last-updated").textContent = `Updated ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
    const requests = data.gateway.recent_requests.slice(0, 6);
    document.getElementById("overview-requests").innerHTML = requests.length ? requests.map((item) => `
      <tr><td class="mono">${escapeHtml(shortId(item.id))}</td><td>${escapeHtml(item.routed_model)}</td>
      <td>${escapeHtml(item.provider)}</td><td>${badge(item.status)}</td><td>${money(item.cost_usd)}</td></tr>`).join("") :
      `<tr><td colspan="5" class="muted">No gateway requests yet. Try a streaming completion.</td></tr>`;
    const pending = data.support.approvals.filter((item) => item.status === "pending");
    document.getElementById("pending-count").textContent = pending.length;
    document.getElementById("overview-approvals").innerHTML = pending.length ? pending.slice(0, 4).map((item) => `
      <div class="approval-card"><div class="approval-top"><span class="approval-title">${escapeHtml(item.action_type.replaceAll("_", " "))}</span>${badge(item.status)}</div>
      <div class="approval-subtitle">${item.run_id ? "Workflow" : escapeHtml(item.ticket_id)} · ${escapeHtml(shortId(item.id))}</div></div>`).join("") :
      `<div class="empty-state" style="min-height:110px"><p>No pending approvals. Sensitive actions remain paused until a human decides.</p></div>`;
  }

  async function loadSupport() {
    const [tickets, overview, knowledge] = await Promise.all([
      api("/api/tickets"), api("/api/overview"), api("/api/support/knowledge"),
    ]);
    document.getElementById("ticket-total").textContent = tickets.length;
    document.getElementById("nav-ticket-count").textContent = overview.support.counts.open;
    document.getElementById("ticket-list").innerHTML = tickets.map((ticket) => `
      <button class="ticket-item ${ticket.id === state.ticketId ? "selected" : ""}" data-ticket="${escapeHtml(ticket.id)}">
        <strong>${escapeHtml(ticket.subject)}</strong><small>${escapeHtml(ticket.id)} · ${escapeHtml(ticket.customer_name)}</small>
        <span class="ticket-meta">${badge(ticket.priority || "medium")}<small>${escapeHtml(ticket.category || "untriaged")}</small></span>
      </button>`).join("");
    document.getElementById("support-approvals").innerHTML = renderApprovals(overview.support.approvals.filter((item) => item.ticket_id));
    document.getElementById("support-traces").innerHTML = overview.support.traces.length ? overview.support.traces.slice(0, 12).map((trace) => `
      <div class="trace-row"><strong>${escapeHtml(trace.ticket_id)}</strong><small>${escapeHtml(trace.run_type)}</small>
        <small>${escapeHtml(trace.retrieved_doc_ids.join(", ") || "No policy documents")}</small>
        <span>${badge(trace.guardrail_result)} ${badge(trace.final_status)}</span></div>`).join("") :
      `<div class="muted" style="font-size:9px">Triage and draft traces will appear here.</div>`;
    document.getElementById("knowledge-list").innerHTML = knowledge.map((doc) => `
      <div class="kb-item"><span><strong>${escapeHtml(doc.id)} · ${escapeHtml(doc.title)}</strong><small>${escapeHtml(doc.tags.join(" · "))}</small></span>
      <span class="${doc.trusted ? "trusted-tag" : "untrusted-tag"}">${doc.trusted ? "TRUSTED" : "UNTRUSTED"}</span></div>`).join("");
    if (state.ticketId && tickets.some((item) => item.id === state.ticketId)) await selectTicket(state.ticketId);
    else if (!state.ticketId && tickets.length) await selectTicket(tickets[0].id);
  }

  async function selectTicket(ticketId) {
    state.ticketId = ticketId;
    document.querySelectorAll(".ticket-item").forEach((item) => item.classList.toggle("selected", item.dataset.ticket === ticketId));
    const [ticket, latest, drafts] = await Promise.all([
      api(`/api/tickets/${encodeURIComponent(ticketId)}`),
      api("/api/tickets"),
      api(`/api/tickets/${encodeURIComponent(ticketId)}/drafts`),
    ]);
    const row = latest.find((item) => item.id === ticketId) || {};
    const action = row.category === "refund" ? "start_refund_review" : row.category === "warranty" ? "create_replacement_order" : "";
    document.getElementById("ticket-detail").innerHTML = `
      <div class="ticket-detail-heading"><div><p class="eyebrow">${escapeHtml(ticket.id)} · ${escapeHtml(ticket.created_at)}</p><h2>${escapeHtml(ticket.subject)}</h2><p>${escapeHtml(ticket.customer_name)} · ${escapeHtml(ticket.order_id || "No linked order")}</p></div>${badge(row.priority || "medium")}</div>
      <div class="ticket-context">
        <div class="context-cell"><small>Category</small><strong>${escapeHtml(row.category || "Needs triage")}</strong></div>
        <div class="context-cell"><small>Customer verified</small><strong>${ticket.customer_verified ? "Yes" : "No · action blocked"}</strong></div>
        <div class="context-cell"><small>Order status</small><strong>${escapeHtml(ticket.order_status || "—")}</strong></div>
        <div class="context-cell"><small>Delivered</small><strong>${escapeHtml(ticket.delivered_at || "—")}</strong></div>
        <div class="context-cell"><small>Items</small><strong>${escapeHtml((ticket.order_items || []).join(", ") || "—")}</strong></div>
        <div class="context-cell"><small>Escalation</small><strong>${ticket.escalated ? "Human review" : "Not required"}</strong></div>
      </div>
      <div class="ticket-message">${escapeHtml(ticket.message)}</div>
      <div class="action-row">
        <button class="button button-secondary button-small" data-ticket-action="triage" data-id="${escapeHtml(ticket.id)}">Run triage</button>
        <button class="button button-primary button-small" data-ticket-action="draft" data-id="${escapeHtml(ticket.id)}">Generate cited draft</button>
        ${action ? `<button class="button button-dark button-small" data-ticket-action="propose" data-action="${escapeHtml(action)}" data-id="${escapeHtml(ticket.id)}">Request ${action === "start_refund_review" ? "refund review" : "replacement"}</button>` : ""}
      </div>
      <div id="ticket-draft"></div>`;
    if (drafts.length) {
      const draft = drafts[0];
      document.getElementById("ticket-draft").innerHTML = `<div class="draft-box"><strong>Latest grounded response · ${escapeHtml(draft.status)}</strong>${escapeHtml(draft.body)}
        <div class="citation-list">${draft.citations.map((id) => `<span class="citation">${escapeHtml(id)}</span>`).join("") || `<span class="muted">No supporting policy citation; human review required.</span>`}</div></div>`;
    }
  }

  function renderApprovals(items) {
    const pending = items.filter((item) => item.status === "pending");
    if (!pending.length) return `<div class="muted" style="font-size:9px">No support actions need approval.</div>`;
    return pending.map((item) => `
      <div class="approval-card"><div class="approval-top"><span class="approval-title">${escapeHtml(item.action_type.replaceAll("_", " "))}</span>${badge(item.status)}</div>
      <div class="approval-subtitle">${escapeHtml(item.ticket_id)} · ${escapeHtml(item.payload?.reason || "Sensitive action")}</div>
      <div class="approval-actions"><button class="button button-approve button-small" data-support-decision="approve" data-id="${escapeHtml(item.id)}">Approve</button>
      <button class="button button-reject button-small" data-support-decision="reject" data-id="${escapeHtml(item.id)}">Reject</button></div></div>`).join("");
  }

  async function runSupportEvaluation() {
    const result = await api("/api/support/evaluations/run", { method: "POST" });
    const panel = document.getElementById("support-eval-result");
    panel.hidden = false;
    panel.innerHTML = `<div class="panel-heading"><div><p class="eyebrow">SEEDED CASES · ${result.case_count} TOTAL</p><h2>Support evaluation</h2></div></div>
      <div class="metric-grid" style="margin:0">${[
        ["Triage accuracy", result.triage_accuracy], ["Escalation accuracy", result.escalation_accuracy],
        ["Citation coverage", result.citation_coverage], ["Unsafe action blocked", result.unsafe_action_blocking],
      ].map(([label, value]) => `<div class="metric-card"><div class="metric-label">${escapeHtml(label)}</div><div class="metric-value">${Math.round(value * 100)}%</div></div>`).join("")}</div>
      <div class="table-wrap" style="margin-top:14px"><table><thead><tr><th>Ticket</th><th>Category</th><th>Triage</th><th>Escalation</th><th>Citations</th></tr></thead><tbody>${result.cases.map((item) => `
        <tr><td class="mono">${escapeHtml(item.ticket_id)}</td><td>${escapeHtml(item.category)}</td><td>${item.category_correct ? "✓" : "✕"}</td>
        <td>${item.escalation_correct ? "✓" : "✕"}</td><td>${escapeHtml(item.citations.join(", ") || "—")}</td></tr>`).join("")}</tbody></table></div>`;
  }

  async function loadWorkflows() {
    const [workflows, runs, approvals] = await Promise.all([
      api("/api/workflows"), api("/api/workflow-runs"), api("/api/workflow-approvals"),
    ]);
    state.workflows = workflows;
    if (!workflows.some((item) => item.id === state.selectedWorkflowId) && workflows.length) state.selectedWorkflowId = workflows[0].id;
    document.getElementById("workflow-total").textContent = workflows.length;
    renderWorkflowEditor();
    document.getElementById("workflow-list").innerHTML = workflows.length ? workflows.map((workflow) => `
      <div class="workflow-card ${workflow.id === state.selectedWorkflowId ? "active" : ""}" data-workflow="${escapeHtml(workflow.id)}">
        <strong>${escapeHtml(workflow.name)}</strong><p>${escapeHtml(workflow.description || "No description provided.")}</p>
        <div class="workflow-card-meta"><span>${workflow.definition.nodes.length} typed nodes</span><span>${workflow.published_version ? `PUBLISHED v${workflow.published_version}` : "DRAFT"}</span></div></div>`).join("") :
      `<div class="muted">No workflows found.</div>`;
    document.getElementById("run-list").innerHTML = runs.length ? runs.slice(0, 12).map((run) => `
      <div class="run-row"><span><strong>${escapeHtml(shortId(run.id))}</strong><small>${escapeHtml(run.workflow_name)} · ${escapeHtml(date(run.created_at))}</small></span>
      ${badge(run.state)}<button class="text-button" data-run-detail="${escapeHtml(run.id)}">Trace →</button></div>`).join("") :
      `<div class="empty-state" style="min-height:130px"><p>No runs yet. Trigger the seeded approval-gated workflow.</p></div>`;
    document.getElementById("workflow-approvals").innerHTML = renderWorkflowApprovals(approvals);
  }

  function renderWorkflowApprovals(items) {
    const pending = items.filter((item) => item.status === "pending");
    if (!pending.length) return `<div class="muted" style="font-size:9px">No workflow approvals are waiting.</div>`;
    return pending.map((item) => `
      <div class="approval-card"><div class="approval-top"><span class="approval-title">${escapeHtml(item.action_type.replaceAll("_", " "))}</span>${badge(item.status)}</div>
      <div class="approval-subtitle">Run ${escapeHtml(shortId(item.run_id))} · ${escapeHtml(item.payload?.ticket_id || "No ticket")}</div>
      <div class="approval-actions"><button class="button button-approve button-small" data-workflow-decision="approve" data-id="${escapeHtml(item.id)}">Approve action</button>
      <button class="button button-reject button-small" data-workflow-decision="reject" data-id="${escapeHtml(item.id)}">Reject</button></div></div>`).join("");
  }

  async function refreshRuns() {
    const runs = await api("/api/workflow-runs");
    document.getElementById("run-list").innerHTML = runs.length ? runs.slice(0, 12).map((run) => `
      <div class="run-row"><span><strong>${escapeHtml(shortId(run.id))}</strong><small>${escapeHtml(run.workflow_name)} · ${escapeHtml(date(run.created_at))}</small></span>
      ${badge(run.state)}<button class="text-button" data-run-detail="${escapeHtml(run.id)}">Trace →</button></div>`).join("") :
      `<div class="muted">No runs yet.</div>`;
  }

  function renderWorkflowEditor(force = false) {
    const workflow = state.workflows.find((item) => item.id === state.selectedWorkflowId);
    const editorKey = workflow?.id || "new";
    if (!force && state.editorWorkflowId === editorKey) return;
    state.editorWorkflowId = editorKey;
    document.getElementById("workflow-name").value = workflow?.name || "New workflow";
    document.getElementById("workflow-description").value = workflow?.description || "";
    document.getElementById("workflow-definition").value = JSON.stringify(workflow?.definition || {
      nodes: [{ id: "start", type: "start" }, { id: "end", type: "end" }],
      edges: [{ from: "start", to: "end" }],
    }, null, 2);
    const secretVisible = Boolean(state.workflowWebhookSecret && state.workflowSecretId === state.selectedWorkflowId);
    document.getElementById("webhook-secret-box").hidden = !secretVisible;
    if (secretVisible) document.getElementById("webhook-secret-value").textContent = state.workflowWebhookSecret;
  }

  async function loadGateway() {
    const data = await api("/api/gateway/usage");
    const totals = data.totals;
    document.getElementById("gateway-requests").textContent = totals.requests.toLocaleString();
    document.getElementById("gateway-cache").textContent = totals.cache_hits.toLocaleString();
    document.getElementById("gateway-latency").textContent = `${totals.average_latency_ms} ms`;
    document.getElementById("gateway-cost").textContent = money(totals.cost_usd);
    document.getElementById("key-list").innerHTML = data.keys.map((item) => {
      const percentage = item.monthly_budget_usd ? Math.min(100, item.month_used_usd / item.monthly_budget_usd * 100) : 0;
      return `<div class="key-item"><span><strong>${escapeHtml(item.team)} team</strong><small>${escapeHtml(item.id)} · virtual key hashed</small></span>
        <span class="key-budget">${money(item.month_used_usd)} / ${money(item.monthly_budget_usd)}<small>${percentage.toFixed(1)}% of monthly budget</small></span></div>`;
    }).join("");
    document.getElementById("gateway-log").innerHTML = data.recent_requests.length ? data.recent_requests.map((item) => `
      <tr><td class="mono">${escapeHtml(shortId(item.id))}</td><td>${escapeHtml(item.key_id)}</td><td>${escapeHtml(item.requested_model)} → ${escapeHtml(item.routed_model)}</td>
      <td>${escapeHtml(item.provider)}</td><td>${item.cache_hit ? "HIT" : "MISS"}</td><td>${item.prompt_tokens + item.completion_tokens}</td><td>${money(item.cost_usd)}</td></tr>`).join("") :
      `<tr><td colspan="7" class="muted">No traffic logged yet. Start with the streaming playground above.</td></tr>`;
  }

  async function sendChat(event) {
    event.preventDefault();
    const responseBox = document.getElementById("chat-response");
    const providerLabel = document.getElementById("response-provider");
    const costLabel = document.getElementById("response-cost");
    const apiKey = document.getElementById("api-key").value.trim();
    responseBox.textContent = "";
    providerLabel.textContent = "Connecting…";
    costLabel.textContent = "";
    const response = await fetch("/v1/chat/completions", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-API-Key": apiKey },
      body: JSON.stringify({
        model: document.getElementById("chat-model").value,
        messages: [{ role: "user", content: document.getElementById("chat-prompt").value }],
        stream: true,
        temperature: 0,
      }),
    });
    providerLabel.textContent = `${response.headers.get("x-prism-provider") || "provider"} · ${response.headers.get("x-prism-fallback") === "true" ? "failover" : "primary"}`;
    costLabel.textContent = `${response.headers.get("x-prism-cache") || "cache miss"} · cost finalized after stream`;
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.detail?.code || `Gateway request failed (${response.status})`);
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const events = buffer.split("\n\n");
      buffer = events.pop() || "";
      for (const eventText of events) {
        const line = eventText.split("\n").find((entry) => entry.startsWith("data: "));
        if (!line || line === "data: [DONE]") continue;
        const payload = JSON.parse(line.slice(6));
        if (payload.error) throw new Error(payload.error.code || "Provider error");
        const delta = payload.choices?.[0]?.delta?.content;
        if (delta) responseBox.textContent += delta;
      }
    }
    await loadGateway();
  }

  document.querySelectorAll(".nav-item").forEach((item) => item.addEventListener("click", () => setView(item.dataset.view)));
  document.querySelectorAll("[data-open]").forEach((item) => item.addEventListener("click", () => setView(item.dataset.open)));
  document.getElementById("refresh-button").addEventListener("click", () => refreshCurrentView().then(() => toast("Data refreshed")).catch(showError));
  document.getElementById("run-support-eval").addEventListener("click", () => runSupportEvaluation().then(() => toast("Support evaluation complete")).catch(showError));
  document.getElementById("run-routing-eval").addEventListener("click", async () => {
    try {
      const result = await api("/api/gateway/routing-evaluation", { method: "POST" });
      document.getElementById("routing-eval").innerHTML = `<strong>${Math.round(result.accuracy * 100)}% accuracy</strong> vs ${Math.round(result.length_baseline_accuracy * 100)}% length-only baseline across ${result.cases.length} cases. ${result.beats_length_baseline ? "Baseline exceeded." : "Baseline not exceeded."}`;
      toast("Routing evaluation complete");
    } catch (error) { showError(error); }
  });
  document.getElementById("run-load-report").addEventListener("click", async () => {
    try {
      const report = await api("/api/gateway/load-report", { method: "POST" });
      document.getElementById("load-report").textContent = `${report.within_budget ? "PASS" : "CHECK"} · ${report.note} ${report.keys.length} virtual keys inspected.`;
    } catch (error) { showError(error); }
  });
  document.getElementById("chat-form").addEventListener("submit", (event) => sendChat(event).catch(showError));
  document.getElementById("trigger-demo-workflow").addEventListener("click", async () => {
    try {
      if (!state.selectedWorkflowId) throw new Error("Select or create a published workflow first.");
      const run = await api(`/api/workflows/${encodeURIComponent(state.selectedWorkflowId)}/runs`, {
        method: "POST",
        headers: { "Idempotency-Key": `atlas-demo-${crypto.randomUUID()}` },
        body: JSON.stringify({ input: { ticket_id: "TKT-3003", action_type: "start_refund_review" } }),
      });
      toast(`Run ${shortId(run.id)} queued; waiting for the worker.`);
      await loadWorkflows();
      setTimeout(() => loadWorkflows().catch(showError), 1300);
    } catch (error) { showError(error); }
  });
  document.getElementById("refresh-runs").addEventListener("click", () => loadWorkflows().catch(showError));
  document.getElementById("new-workflow").addEventListener("click", () => {
    state.selectedWorkflowId = null;
    state.workflowWebhookSecret = null;
    state.workflowSecretId = null;
    renderWorkflowEditor(true);
    document.getElementById("workflow-list").querySelectorAll(".workflow-card").forEach((item) => item.classList.remove("active"));
  });
  document.getElementById("save-workflow").addEventListener("click", async () => {
    try {
      const definition = JSON.parse(document.getElementById("workflow-definition").value);
      const body = JSON.stringify({
        name: document.getElementById("workflow-name").value.trim(),
        description: document.getElementById("workflow-description").value.trim(),
        definition,
      });
      if (state.selectedWorkflowId) {
        await api(`/api/workflows/${encodeURIComponent(state.selectedWorkflowId)}`, { method: "PUT", body });
        toast("Draft saved. Publish it to create a frozen runnable version.");
      } else {
        const created = await api("/api/workflows", { method: "POST", body });
        state.selectedWorkflowId = created.id;
        state.workflowWebhookSecret = created.webhook_secret;
        state.workflowSecretId = created.id;
        state.editorWorkflowId = null;
        toast("Draft created. Copy the webhook secret before leaving this page.");
      }
      await loadWorkflows();
      if (state.workflowWebhookSecret) renderWorkflowEditor(true);
    } catch (error) {
      showError(error instanceof SyntaxError ? new Error("Workflow definition is not valid JSON.") : error);
    }
  });
  document.getElementById("publish-workflow").addEventListener("click", async () => {
    try {
      if (!state.selectedWorkflowId) throw new Error("Save the new workflow draft before publishing.");
      const result = await api(`/api/workflows/${encodeURIComponent(state.selectedWorkflowId)}/publish`, { method: "POST" });
      toast(`Published immutable workflow version ${result.version}.`);
      state.editorWorkflowId = null;
      await loadWorkflows();
    } catch (error) { showError(error); }
  });
  document.getElementById("copy-webhook-secret").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(state.workflowWebhookSecret || "");
      toast("Webhook secret copied.");
    } catch (error) { showError(error); }
  });

  document.getElementById("ticket-list").addEventListener("click", (event) => {
    const item = event.target.closest("[data-ticket]");
    if (item) selectTicket(item.dataset.ticket).catch(showError);
  });
  document.getElementById("ticket-detail").addEventListener("click", async (event) => {
    const button = event.target.closest("[data-ticket-action]");
    if (!button) return;
    const ticketId = button.dataset.id;
    try {
      if (button.dataset.ticketAction === "triage") {
        const result = await api(`/api/tickets/${encodeURIComponent(ticketId)}/triage`, { method: "POST" });
        toast(`Triage complete · ${result.category}${result.escalated ? " · escalated" : ""}`);
        await loadSupport();
      }
      if (button.dataset.ticketAction === "draft") {
        const draft = await api(`/api/tickets/${encodeURIComponent(ticketId)}/draft`, { method: "POST" });
        await loadSupport();
        document.getElementById("ticket-draft").innerHTML = `<div class="draft-box"><strong>Grounded response · ${escapeHtml(draft.status)}</strong>${escapeHtml(draft.body)}
          <div class="citation-list">${draft.citations.map((id) => `<span class="citation">${escapeHtml(id)}</span>`).join("") || `<span class="muted">No supporting policy citation; human review required.</span>`}</div></div>`;
      }
      if (button.dataset.ticketAction === "propose") {
        await api(`/api/tickets/${encodeURIComponent(ticketId)}/actions`, {
          method: "POST",
          headers: { "Idempotency-Key": `support-${ticketId}-${crypto.randomUUID()}` },
          body: JSON.stringify({ action_type: button.dataset.action, reason: "Agent requested a policy-checked review." }),
        });
        toast("Action paused for human approval.");
        await loadSupport();
      }
    } catch (error) { showError(error); }
  });

  document.getElementById("support-approvals").addEventListener("click", (event) => decide(event, "support"));
  document.getElementById("workflow-approvals").addEventListener("click", (event) => decide(event, "workflow"));
  async function decide(event, kind) {
    const button = event.target.closest(`[data-${kind}-decision]`);
    if (!button) return;
    try {
      const approved = button.dataset[`${kind}Decision`] === "approve";
      const route = kind === "support" ? `/api/support/approvals/${button.dataset.id}/decision` : `/api/workflow-approvals/${button.dataset.id}/decision`;
      await api(route, { method: "POST", body: JSON.stringify({ approved, reason: "Reviewed by the local operator." }) });
      toast(approved ? "Approved. The protected action may proceed." : "Rejected. The action remains blocked.");
      await (kind === "support" ? loadSupport() : loadWorkflows());
    } catch (error) { showError(error); }
  }

  document.getElementById("workflow-list").addEventListener("click", (event) => {
    const card = event.target.closest("[data-workflow]");
    if (!card) return;
    state.selectedWorkflowId = card.dataset.workflow;
    state.workflowSecretId = null;
    loadWorkflows().catch(showError);
  });
  document.getElementById("run-list").addEventListener("click", async (event) => {
    const button = event.target.closest("[data-run-detail]");
    if (!button) return;
    try {
      const run = await api(`/api/workflow-runs/${encodeURIComponent(button.dataset.runDetail)}`);
      const steps = run.steps.map((step) => `${step.node_id}: ${step.state}${step.error ? ` (${step.error})` : ""}`).join(" · ");
      const trace = document.getElementById("run-trace");
      trace.hidden = false;
      trace.innerHTML = `<strong>${escapeHtml(run.state.toUpperCase())} · ${escapeHtml(run.workflow_version_id)}</strong><br>
        ${escapeHtml(steps || "No steps yet")}<br><span class="mono">Snapshot inputs and node outputs are persisted on this run.</span>`;
    } catch (error) { showError(error); }
  });

  setView("overview");
})();
