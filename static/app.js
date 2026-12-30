const state = {
  token: localStorage.getItem("barber_token") || null,
  usuario: null,
  barbeariaId: null,
  barbearias: [],
  barbeiros: [],
  servicos: [],
  filtroBarbeiroId: null,
  dataAtual: hojeLocalISO(),
  slotSelecionado: null,
};

const $ = (id) => document.getElementById(id);

function hojeLocalISO() {
  const d = new Date();
  const ano = d.getFullYear();
  const mes = String(d.getMonth() + 1).padStart(2, "0");
  const dia = String(d.getDate()).padStart(2, "0");
  return `${ano}-${mes}-${dia}`;
}

function somarDiasISO(iso, delta) {
  const [a, m, d] = iso.split("-").map(Number);
  const dt = new Date(a, m - 1, d + delta);
  return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, "0")}-${String(dt.getDate()).padStart(2, "0")}`;
}

function formatarMoeda(valor) {
  return Number(valor || 0).toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
}

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatarTextoWhatsApp(texto) {
  let html = esc(String(texto || ""));
  html = html.replace(/\*\*\s*([^*\n]+?)\s*\*\*/g, "<strong>$1</strong>");
  html = html.replace(/\*([^*\n]+?)\*/g, "<strong>$1</strong>");
  html = html.replace(/(^|[\s(])_([^_\n]+?)_(?=$|[\s.,!?:;)])/g, "$1<em>$2</em>");
  return html.replace(/\n/g, "<br>");
}


function linkWhatsApp(tel) {
  const dig = String(tel || "").replace(/\D+/g, "");
  if (!dig) return null;
  const completo = dig.length <= 11 ? `55${dig}` : dig;
  return `https://wa.me/${completo}`;
}

let toastTimer = null;
function showToast(msg, isError = false) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.toggle("error", isError);
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 3400);
}

async function apiFetch(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (state.token) {
    headers["Authorization"] = `Bearer ${state.token}`;
  }

  let url = path;
  let bodyObj = options.body ? { ...options.body } : null;

  const precisaBarbearia =
    state.usuario?.perfil === "superadmin" &&
    state.barbeariaId &&
    !path.startsWith("/auth") &&
    !path.startsWith("/barbearias") &&
    !path.startsWith("/superadmin");

  if (precisaBarbearia) {
    if (method === "GET" || method === "DELETE") {
      const sep = url.includes("?") ? "&" : "?";
      url = `${url}${sep}barbearia_id=${state.barbeariaId}`;
    } else if (bodyObj && bodyObj.barbearia_id == null) {
      bodyObj.barbearia_id = Number(state.barbeariaId);
    }
  }

  const resp = await fetch(url, {
    method,
    headers,
    body: bodyObj ? JSON.stringify(bodyObj) : undefined,
  });

  if (resp.status === 401 && !path.startsWith("/auth/login")) {
    fazerLogout();
    throw new Error("Sessão expirada. Faça login novamente.");
  }
  if (resp.status === 204) return null;

  const data = await resp.json().catch(() => ({}));
  if (resp.status === 403 && !path.startsWith("/auth/login") && /suspens/i.test(String(data.detail || ""))) {
    fazerLogout();
    const errBox = $("login-error");
    if (errBox) {
      errBox.textContent = data.detail;
      errBox.classList.remove("hidden");
    }
    throw new Error(data.detail);
  }
  if (!resp.ok) {
    throw new Error(data.detail || `Erro HTTP ${resp.status}`);
  }
  return data;
}

// ---------- AUTH & INICIALIZAÇÃO ----------
async function iniciarSessao() {
  if (!state.token) {
    mostrarLogin();
    return;
  }
  try {
    state.usuario = await apiFetch("/auth/me");
    await carregarAmbienteAutenticado();
  } catch {
    fazerLogout();
  }
}

function mostrarLogin() {
  $("login-screen").classList.remove("hidden");
  $("app-shell").classList.add("hidden");
}

function fazerLogout() {
  localStorage.removeItem("barber_token");
  state.token = null;
  state.usuario = null;
  state.barbeariaId = null;
  mostrarLogin();
}

async function carregarAmbienteAutenticado() {
  $("login-screen").classList.add("hidden");
  $("app-shell").classList.remove("hidden");

  const u = state.usuario;
  $("topbar-user").textContent = `${u.nome} • ${u.perfil.toUpperCase()}`;

  const podeGerir = u.perfil === "dono" || u.perfil === "superadmin";
  $("nav-item-gestao").classList.toggle("hidden", !podeGerir);
  $("card-superadmin-barbearias").classList.toggle("hidden", u.perfil !== "superadmin");

  if (u.perfil === "superadmin") {
    await carregarBarbeariasSuperAdmin();
  } else {
    $("superadmin-barbearia-select").classList.add("hidden");
    state.barbeariaId = u.barbearia_id;
  }

  state.filtroBarbeiroId = u.perfil === "barbeiro" ? u.barbeiro_id : null;
  $("agenda-data").value = state.dataAtual;
  $("bl-data").value = state.dataAtual;

  await recarregarCatalogos();
  await carregarAgenda();
}

async function recarregarCatalogos() {
  const [barbeiros, servicos] = await Promise.all([
    apiFetch("/barbeiros"),
    apiFetch("/servicos"),
  ]);
  state.barbeiros = barbeiros;
  state.servicos = servicos;

  renderFiltroBarbeiros();
  renderSelectsOperacionais();
  renderListasGestao();
}

function renderFiltroBarbeiros() {
  const container = $("filtro-barbeiros");
  const chips = [
    `<button class="chip ${state.filtroBarbeiroId === null ? "active" : ""}" data-barbeiro="">Todos</button>`,
    ...state.barbeiros.map(
      (b) =>
        `<button class="chip ${state.filtroBarbeiroId === b.id ? "active" : ""}" data-barbeiro="${b.id}">${esc(b.nome)}</button>`
    ),
  ];
  container.innerHTML = chips.join("");
  container.querySelectorAll(".chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.filtroBarbeiroId = btn.dataset.barbeiro ? Number(btn.dataset.barbeiro) : null;
      renderFiltroBarbeiros();
      carregarAgenda();
    });
  });
}

function renderSelectsOperacionais() {
  const optsServicos = state.servicos
    .map((s) => `<option value="${s.id}">${esc(s.nome)} (${s.duracao_minutos}min • ${formatarMoeda(s.preco)})</option>`)
    .join("");
  $("ag-servico").innerHTML = optsServicos || `<option value="">Cadastre um serviço</option>`;

  const optsBarbeiros = state.barbeiros
    .map((b) => `<option value="${b.id}">${esc(b.nome)}</option>`)
    .join("");
  $("ag-barbeiro").innerHTML = optsBarbeiros || `<option value="">Cadastre um barbeiro</option>`;

  const blSelect = $("bl-barbeiro");
  if (state.usuario?.perfil === "barbeiro") {
    const proprio = state.barbeiros.find((b) => b.id === state.usuario.barbeiro_id);
    blSelect.innerHTML = proprio ? `<option value="${proprio.id}">${esc(proprio.nome)}</option>` : "";
    blSelect.disabled = true;
  } else {
    blSelect.disabled = false;
    const optTodos = state.barbeiros.length > 1
      ? `<option value="TODOS">Todos os barbeiros (Barbearia inteira)</option>`
      : "";
    blSelect.innerHTML = optsBarbeiros + optTodos;
  }
}

// ---------- AGENDA ----------
let _carregandoAgenda = false;
let _ultimaAssinaturaAgenda = null;

async function carregarAgenda(opcoes = {}) {
  const { silencioso = false } = opcoes;
  if (silencioso && _carregandoAgenda) return;

  const data = state.dataAtual;
  const qBarb = state.filtroBarbeiroId ? `&barbeiro_id=${state.filtroBarbeiroId}` : "";
  _carregandoAgenda = true;

  try {
    const [agenda, bloqueios] = await Promise.all([
      apiFetch(`/agendamentos?data=${data}${qBarb}`),
      apiFetch(`/bloqueios?data=${data}${qBarb}`),
    ]);

    const assinatura = JSON.stringify({ data, qBarb, agenda, bloqueios });
    const mudou = assinatura !== _ultimaAssinaturaAgenda;
    const modalAberto = !$("modal-agendamento")?.classList.contains("hidden");

    if (!silencioso || (mudou && !modalAberto)) {
      _ultimaAssinaturaAgenda = assinatura;
      const r = agenda.resumo;
      $("kpi-confirmados").textContent = r.confirmados;
      $("kpi-concluidos").textContent = r.concluidos;
      $("kpi-previsto").textContent = formatarMoeda(r.faturamento_previsto);
      $("kpi-faturado").textContent = formatarMoeda(r.faturamento_concluido);

      renderListaAgendamentos(agenda.itens);
      renderBloqueiosResumo(bloqueios);
    }

    if (data === hojeLocalISO() && (!state.filtroBarbeiroId || state.usuario?.perfil === "barbeiro")) {
      if (typeof processarAgendamentosHoje === "function") {
        processarAgendamentosHoje(agenda.itens || [], silencioso);
      }
    }

    if (!silencioso) {
      carregarPendenciasAgenda();
      carregarNotificacoesPainel(false);
      atualizarAvisoConfiguracaoInicial();
    } else if (mudou) {
      carregarPendenciasAgenda();
    }
  } catch (err) {
    if (!silencioso) {
      showToast(err.message, true);
    }
  } finally {
    _carregandoAgenda = false;
  }
}

function renderListaAgendamentos(itens) {
  const el = $("lista-agendamentos");
  if (!itens.length) {
    el.innerHTML = `<div class="empty-state">Nenhum agendamento para esta data.<br/>Toque em <strong>+ Novo Encaixe</strong> para registrar um cliente.</div>`;
    return;
  }

  el.innerHTML = itens
    .map((ag) => {
      const wa = linkWhatsApp(ag.cliente_telefone);
      const telHtml = wa
        ? ` • <a class="wa-link" href="${wa}" target="_blank" rel="noopener">WhatsApp</a>`
        : "";

      const podeAlterar =
        state.usuario.perfil !== "barbeiro" || state.usuario.barbeiro_id === ag.barbeiro_id;

      let botoes = "";
      if (podeAlterar && ag.status === "confirmado") {
        botoes = `
          <div class="ag-actions">
            <button class="btn btn-ok btn-sm" onclick="alterarStatus(${ag.id}, 'concluido')">✓ Concluir</button>
            <button class="btn btn-warn btn-sm" onclick="alterarStatus(${ag.id}, 'faltou')">Faltou</button>
            <button class="btn btn-danger btn-sm" onclick="alterarStatus(${ag.id}, 'cancelado')">Cancelar</button>
          </div>`;
      } else if (podeAlterar && ag.status !== "confirmado") {
        botoes = `
          <div class="ag-actions">
            <button class="btn btn-ghost btn-sm" onclick="alterarStatus(${ag.id}, 'confirmado')">↺ Reabrir</button>
          </div>`;
      }

      return `
        <article class="ag-card status-${esc(ag.status)}">
          <div class="ag-top">
            <div>
              <div class="ag-time">${esc(ag.hora_inicio)} – ${esc(ag.hora_fim)}</div>
              <div class="ag-client">${esc(ag.cliente_nome)}</div>
              <div class="ag-meta">
                ${esc(ag.servico_nome)} • ${formatarMoeda(ag.preco_cobrado)} • ${esc(ag.barbeiro_nome)}${telHtml}
              </div>
              ${ag.observacoes ? `<div class="ag-meta">Obs.: ${esc(ag.observacoes)}</div>` : ""}
            </div>
            <div class="badges-row">
              <span class="badge badge-${esc(ag.origem)}">${esc(ag.origem)}</span>
              <span class="badge badge-${esc(ag.status)}">${esc(ag.status)}</span>
            </div>
          </div>
          ${botoes}
        </article>`;
    })
    .join("");
}

function renderBloqueiosResumo(bloqueios) {
  const sec = $("secao-bloqueios-dia");
  const el = $("lista-bloqueios-resumo");
  if (!bloqueios.length) {
    sec.classList.add("hidden");
    return;
  }
  sec.classList.remove("hidden");
  el.innerHTML = bloqueios.map(cardBloqueioHTML).join("");
}

function cardBloqueioHTML(bl) {
  const podeRemover =
    state.usuario.perfil !== "barbeiro" || state.usuario.barbeiro_id === bl.barbeiro_id;
  const diaInteiro = bl.hora_inicio === "00:00" && bl.hora_fim === "23:59";
  const periodo = diaInteiro ? "Dia inteiro" : `${esc(bl.hora_inicio)} – ${esc(bl.hora_fim)}`;
  const motivoPadrao = diaInteiro ? "Dia inteiro bloqueado" : "Horário bloqueado";
  return `
    <div class="mini-item">
      <div>
        <strong>⛔ ${periodo}</strong> • ${esc(bl.barbeiro_nome)}
        <div class="muted">${esc(bl.motivo || motivoPadrao)}</div>
      </div>
      ${podeRemover ? `<button class="btn btn-danger btn-sm" onclick="deletarBloqueio(${bl.id})">Remover</button>` : ""}
    </div>`;
}

window.alterarStatus = async (id, novoStatus) => {
  try {
    await apiFetch(`/agendamentos/${id}/status`, {
      method: "PATCH",
      body: { status: novoStatus },
    });
    showToast(`Status atualizado para "${novoStatus}".`);
    await carregarAgenda();
  } catch (err) {
    showToast(err.message, true);
  }
};

window.deletarBloqueio = async (id) => {
  try {
    await apiFetch(`/bloqueios/${id}`, { method: "DELETE" });
    showToast("Bloqueio removido.");
    await Promise.all([carregarAgenda(), carregarBloqueiosAba()]);
  } catch (err) {
    showToast(err.message, true);
  }
};

// ---------- MODAL NOVO AGENDAMENTO ----------
async function abrirModalAgendamento(clientePrefill = null) {
  $("ag-error").classList.add("hidden");
  $("ag-data").value = state.dataAtual;
  $("ag-fora-expediente").checked = false;
  $("ag-hora-manual-box").classList.add("hidden");
  $("ag-obs").value = "";
  $("ag-cliente-nome").value = clientePrefill?.nome || "";
  $("ag-cliente-telefone").value = clientePrefill?.telefone || "";

  if (state.filtroBarbeiroId) {
    $("ag-barbeiro").value = String(state.filtroBarbeiroId);
  }

  $("modal-agendamento").classList.remove("hidden");
  await carregarSlotsDisponiveis();
}

function fecharModalAgendamento() {
  $("modal-agendamento").classList.add("hidden");
}

async function carregarSlotsDisponiveis() {
  const slotsBox = $("ag-slots");
  state.slotSelecionado = null;

  const data = $("ag-data").value;
  const servicoId = $("ag-servico").value;
  const barbeiroId = $("ag-barbeiro").value;
  if (!data || !servicoId || !barbeiroId) {
    slotsBox.innerHTML = `<span class="muted">Selecione serviço, barbeiro e data.</span>`;
    return;
  }

  slotsBox.innerHTML = `<span class="muted">Calculando horários...</span>`;
  try {
    const resp = await apiFetch(
      `/disponibilidade?data=${data}&servico_id=${servicoId}&barbeiro_id=${barbeiroId}`
    );
    const info = resp.barbeiros[0];
    if (!info || !info.atende_no_dia) {
      slotsBox.innerHTML = `<span class="muted">Barbeiro sem expediente neste dia. Marque "Encaixe manual" para forçar.</span>`;
      return;
    }
    if (!info.horarios.length) {
      slotsBox.innerHTML = `<span class="muted">Sem horários livres neste dia.</span>`;
      return;
    }

    slotsBox.innerHTML = info.horarios
      .map(
        (h) =>
          `<button type="button" class="slot-btn" data-inicio="${esc(h.inicio_em)}">${esc(h.hora)}</button>`
      )
      .join("");

    slotsBox.querySelectorAll(".slot-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        slotsBox.querySelectorAll(".slot-btn").forEach((b) => b.classList.remove("selected"));
        btn.classList.add("selected");
        state.slotSelecionado = btn.dataset.inicio;
      });
    });
  } catch (err) {
    slotsBox.innerHTML = `<span class="muted">${esc(err.message)}</span>`;
  }
}

// ---------- BLOQUEIOS ABA ----------
async function carregarBloqueiosAba() {
  const data = $("bl-data").value || state.dataAtual;
  try {
    const bloqueios = await apiFetch(`/bloqueios?data=${data}`);
    const el = $("lista-bloqueios-aba");
    el.innerHTML = bloqueios.length
      ? bloqueios.map(cardBloqueioHTML).join("")
      : `<div class="empty-state">Nenhum bloqueio registrado para ${esc(data)}.</div>`;
  } catch (err) {
    showToast(err.message, true);
  }
}

// ---------- CLIENTES ABA ----------
async function carregarClientes(busca = "") {
  try {
    const q = busca ? `?busca=${encodeURIComponent(busca)}` : "";
    const clientes = await apiFetch(`/clientes${q}`);
    const el = $("lista-clientes");
    if (!clientes.length) {
      el.innerHTML = `<div class="empty-state">Nenhum cliente encontrado.</div>`;
      return;
    }
    el.innerHTML = clientes
      .map((c) => {
        const wa = linkWhatsApp(c.telefone);
        return `
          <div class="mini-item">
            <div>
              <strong>${esc(c.nome)}</strong>
              <div class="muted">
                ${esc(c.telefone || "Sem telefone")}
                ${wa ? ` • <a class="wa-link" href="${wa}" target="_blank" rel="noopener">WhatsApp</a>` : ""}
              </div>
              ${c.observacoes ? `<div class="muted">${esc(c.observacoes)}</div>` : ""}
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end;">
              <button class="btn btn-primary btn-sm" onclick='agendarParaCliente(${JSON.stringify({ nome: c.nome, telefone: c.telefone || "" }).replace(/'/g, "&#39;")})'>Agendar</button>
              ${state.usuario?.perfil !== "barbeiro" ? `<button class="btn btn-danger btn-sm" onclick="excluirCliente(${c.id})">Excluir</button>` : ""}
            </div>
          </div>`;
      })
      .join("");
  } catch (err) {
    showToast(err.message, true);
  }
}

window.agendarParaCliente = (cliente) => {
  abrirModalAgendamento(cliente);
};

window.excluirCliente = async (id) => {
  const ok = confirm(
    "Tem certeza que deseja excluir este cliente? O histórico de agendamentos antigos dele também será removido."
  );
  if (!ok) return;
  try {
    await apiFetch(`/clientes/${id}`, { method: "DELETE" });
    showToast("Cliente excluído com sucesso.");
    await Promise.all([
      carregarClientes($("busca-clientes").value),
      carregarAgenda(),
    ]);
  } catch (err) {
    showToast(err.message, true);
  }
};

// ---------- GESTÃO ABA ----------
function renderListasGestao() {
  $("lista-servicos-gestao").innerHTML = state.servicos
    .map(
      (s) => `
      <div class="mini-item">
        <span><strong>${esc(s.nome)}</strong> • ${s.duracao_minutos} min</span>
        <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;justify-content:flex-end;">
          <strong class="text-amber">${formatarMoeda(s.preco)}</strong>
          <button class="btn btn-danger btn-sm" onclick="excluirServico(${s.id})">Excluir</button>
        </div>
      </div>`
    )
    .join("");

  $("lista-barbeiros-gestao").innerHTML = state.barbeiros
    .map(
      (b) => `
      <div class="mini-item">
        <div>
          <strong>${esc(b.nome)}</strong>
          <div class="muted">${esc(b.especialidade || "Barbeiro")}</div>
        </div>
        <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;justify-content:flex-end;">
          <span class="muted">${esc(b.telefone || "")}</span>
          <button class="btn btn-danger btn-sm" onclick="excluirBarbeiro(${b.id})">Excluir</button>
        </div>
      </div>`
    )
    .join("");
}

// ---------- NAVEGAÇÃO ENTRE ABAS ----------
function trocarAba(tabName) {
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
  document.querySelectorAll(".nav-item").forEach((n) => n.classList.remove("active"));
  $(`tab-${tabName}`).classList.add("active");
  document.querySelector(`.nav-item[data-tab="${tabName}"]`)?.classList.add("active");

  if (tabName === "agenda") carregarAgenda();
  if (tabName === "bloqueios") carregarBloqueiosAba();
  if (tabName === "clientes") carregarClientes($("busca-clientes").value);
  if (tabName === "gestao") { carregarStatusWhatsApp(); if (state.usuario?.perfil === "superadmin") carregarBarbeariasSuperAdmin(); }
  if (tabName === "relatorios") carregarRelatorios();
}

// ---------- LISTENERS ----------
$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("login-error").classList.add("hidden");
  try {
    const resp = await apiFetch("/auth/login", {
      method: "POST",
      body: {
        email: $("login-email").value.trim(),
        senha: $("login-senha").value,
      },
    });
    state.token = resp.access_token;
    state.usuario = resp.usuario;
    localStorage.setItem("barber_token", state.token);
    await carregarAmbienteAutenticado();
  } catch (err) {
    $("login-error").textContent = err.message;
    $("login-error").classList.remove("hidden");
  }
});

$("btn-logout").addEventListener("click", fazerLogout);

$("superadmin-barbearia-select").addEventListener("change", async (e) => {
  state.barbeariaId = Number(e.target.value);
  state.filtroBarbeiroId = null;
  await recarregarCatalogos();
  await carregarAgenda();
});

document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.addEventListener("click", () => trocarAba(btn.dataset.tab));
});

$("agenda-data").addEventListener("change", (e) => {
  state.dataAtual = e.target.value;
  $("bl-data").value = state.dataAtual;
  carregarAgenda();
});
$("btn-dia-anterior").addEventListener("click", () => {
  state.dataAtual = somarDiasISO(state.dataAtual, -1);
  $("agenda-data").value = state.dataAtual;
  carregarAgenda();
});
$("btn-dia-proximo").addEventListener("click", () => {
  state.dataAtual = somarDiasISO(state.dataAtual, 1);
  $("agenda-data").value = state.dataAtual;
  carregarAgenda();
});
$("btn-dia-hoje").addEventListener("click", () => {
  state.dataAtual = hojeLocalISO();
  $("agenda-data").value = state.dataAtual;
  carregarAgenda();
});
$("btn-atualizar-agenda").addEventListener("click", carregarAgenda);

$("btn-abrir-agendamento").addEventListener("click", () => abrirModalAgendamento());
$("btn-fechar-modal").addEventListener("click", fecharModalAgendamento);
$("btn-cancelar-modal").addEventListener("click", fecharModalAgendamento);

["ag-servico", "ag-barbeiro", "ag-data"].forEach((id) => {
  $(id).addEventListener("change", carregarSlotsDisponiveis);
});

$("ag-fora-expediente").addEventListener("change", (e) => {
  $("ag-hora-manual-box").classList.toggle("hidden", !e.target.checked);
});

$("form-agendamento").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("ag-error").classList.add("hidden");

  const manual = $("ag-fora-expediente").checked;
  let inicioEm = state.slotSelecionado;
  if (manual) {
    const hora = $("ag-hora-manual").value;
    if (!hora) {
      $("ag-error").textContent = "Informe o horário manual para o encaixe.";
      $("ag-error").classList.remove("hidden");
      return;
    }
    inicioEm = `${$("ag-data").value}T${hora}:00`;
  }

  if (!inicioEm) {
    $("ag-error").textContent = "Selecione um horário disponível antes de confirmar.";
    $("ag-error").classList.remove("hidden");
    return;
  }

  try {
    const criado = await apiFetch("/agendamentos", {
      method: "POST",
      body: {
        barbeiro_id: Number($("ag-barbeiro").value),
        servico_id: Number($("ag-servico").value),
        inicio_em: inicioEm,
        origem: "balcao",
        cliente_nome: $("ag-cliente-nome").value.trim(),
        cliente_telefone: $("ag-cliente-telefone").value.trim() || null,
        observacoes: $("ag-obs").value.trim() || null,
        ignorar_expediente: manual,
      },
    });
    if (typeof registrarAgendamentoLocal === "function") {
      registrarAgendamentoLocal(criado?.id || criado?.agendamento?.id);
    }
    fecharModalAgendamento();
    state.dataAtual = $("ag-data").value;
    $("agenda-data").value = state.dataAtual;
    showToast("Agendamento confirmado na agenda!");
    await carregarAgenda();
  } catch (err) {
    $("ag-error").textContent = err.message;
    $("ag-error").classList.remove("hidden");
  }
});

$("bl-data").addEventListener("change", carregarBloqueiosAba);
function atualizarCamposBloqueioDiaInteiro() {
  const diaInteiro = Boolean($("bl-dia-inteiro")?.checked);
  $("bl-campo-inicio")?.classList.toggle("hidden", diaInteiro);
  $("bl-campo-fim")?.classList.toggle("hidden", diaInteiro);
  if ($("bl-inicio")) $("bl-inicio").required = !diaInteiro;
  if ($("bl-fim")) $("bl-fim").required = !diaInteiro;
  if ($("bl-motivo")) {
    $("bl-motivo").placeholder = diaInteiro
      ? "Ex.: Folga, feriado, viagem"
      : "Ex.: Almoço, compromisso, folga";
  }
}

$("bl-dia-inteiro")?.addEventListener("change", atualizarCamposBloqueioDiaInteiro);
atualizarCamposBloqueioDiaInteiro();

$("form-bloqueio").addEventListener("submit", async (e) => {
  e.preventDefault();
  const data = $("bl-data").value;
  const diaInteiro = Boolean($("bl-dia-inteiro")?.checked);
  const horaInicio = diaInteiro ? "00:00" : $("bl-inicio").value;
  const horaFim = diaInteiro ? "23:59" : $("bl-fim").value;
  const inicioEm = diaInteiro ? `${data}T00:00:00` : `${data}T${horaInicio}:00`;
  const fimEm = diaInteiro ? `${data}T23:59:59` : `${data}T${horaFim}:00`;
  const motivo = $("bl-motivo").value.trim() || null;
  const barbeiroSel = $("bl-barbeiro").value;

  try {
    if (barbeiroSel === "TODOS") {
      const alvos = state.barbeiros.filter((b) => b.ativo !== false);
      if (!alvos.length) {
        showToast("Nenhum barbeiro ativo encontrado.", true);
        return;
      }

      const existentes = await apiFetch(`/bloqueios?data=${data}`).catch(() => []);
      let criados = 0;
      let jaBloqueados = 0;
      const erros = [];

      for (const b of alvos) {
        const duplicado = (existentes || []).some(
          (bl) =>
            bl.barbeiro_id === b.id &&
            ((bl.hora_inicio === "00:00" && bl.hora_fim === "23:59") ||
              (bl.hora_inicio === horaInicio && bl.hora_fim === horaFim))
        );
        if (duplicado) {
          jaBloqueados += 1;
          continue;
        }
        try {
          await apiFetch("/bloqueios", {
            method: "POST",
            body: {
              barbeiro_id: b.id,
              inicio_em: inicioEm,
              fim_em: fimEm,
              motivo,
            },
          });
          criados += 1;
        } catch (errBarb) {
          erros.push(`${b.nome}: ${errBarb.message}`);
        }
      }

      if (criados > 0) $("bl-motivo").value = "";

      if (erros.length) {
        const resumo = criados > 0 ? `Bloqueado para ${criados}. ` : "";
        showToast(`${resumo}Pendência — ${erros.join(" | ")}`, true);
      } else if (criados === 0 && jaBloqueados > 0) {
        showToast("Todos os barbeiros já estavam bloqueados neste período.");
      } else {
        showToast(
          diaInteiro
            ? `Dia inteiro bloqueado para todos os barbeiros (${criados}).`
            : `Horário bloqueado para todos os barbeiros (${criados}).`
        );
      }

      await Promise.all([carregarBloqueiosAba(), carregarAgenda()]);
      return;
    }

    await apiFetch("/bloqueios", {
      method: "POST",
      body: {
        barbeiro_id: Number(barbeiroSel),
        inicio_em: inicioEm,
        fim_em: fimEm,
        motivo,
      },
    });
    $("bl-motivo").value = "";
    showToast(diaInteiro ? "Dia inteiro bloqueado com sucesso." : "Bloqueio salvo com sucesso.");
    await Promise.all([carregarBloqueiosAba(), carregarAgenda()]);
  } catch (err) {
    showToast(err.message, true);
  }
});

let buscaTimer = null;
$("busca-clientes").addEventListener("input", (e) => {
  clearTimeout(buscaTimer);
  buscaTimer = setTimeout(() => carregarClientes(e.target.value), 250);
});

$("btn-toggle-novo-cliente").addEventListener("click", () => {
  $("card-novo-cliente").classList.toggle("hidden");
});
$("btn-cancelar-cliente").addEventListener("click", () => {
  $("card-novo-cliente").classList.add("hidden");
});

$("form-cliente").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await apiFetch("/clientes", {
      method: "POST",
      body: {
        nome: $("cli-nome").value.trim(),
        telefone: $("cli-telefone").value.trim() || null,
        observacoes: $("cli-obs").value.trim() || null,
      },
    });
    e.target.reset();
    $("card-novo-cliente").classList.add("hidden");
    showToast("Cliente cadastrado.");
    await carregarClientes($("busca-clientes").value);
  } catch (err) {
    showToast(err.message, true);
  }
});

$("form-servico").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await apiFetch("/servicos", {
      method: "POST",
      body: {
        nome: $("srv-nome").value.trim(),
        duracao_minutos: Number($("srv-duracao").value),
        preco: Number($("srv-preco").value),
      },
    });
    e.target.reset();
    $("srv-duracao").value = "30";
    showToast("Serviço adicionado.");
    await recarregarCatalogos();
  } catch (err) {
    showToast(err.message, true);
  }
});

$("form-barbeiro").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await apiFetch("/barbeiros", {
      method: "POST",
      body: {
        nome: $("brb-nome").value.trim(),
        telefone: $("brb-telefone").value.trim() || null,
        especialidade: $("brb-especialidade").value.trim() || null,
      },
    });
    e.target.reset();
    showToast("Barbeiro adicionado.");
    await recarregarCatalogos();
  } catch (err) {
    showToast(err.message, true);
  }
});

$("form-barbearia").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await apiFetch("/barbearias", {
      method: "POST",
      body: {
        nome: $("bb-nome").value.trim(),
        slug: $("bb-slug").value.trim().toLowerCase(),
        telefone: $("bb-telefone").value.trim() || null,
        endereco: $("bb-endereco").value.trim() || null,
        dono_nome: $("bb-dono-nome").value.trim(),
        dono_email: $("bb-dono-email").value.trim(),
        dono_senha: $("bb-dono-senha").value,
      },
    });
    e.target.reset();
    showToast("Nova barbearia criada!");
    await carregarAmbienteAutenticado();
  } catch (err) {
    showToast(err.message, true);
  }
});

iniciarSessao();


// ---------- FASE 4: WHATSAPP & SIMULADOR IA ----------
function atualizarVisibilidadeProvedorWA() {
  const prov = $("wa-provider")?.value || "evolution";
  const isMeta = prov === "meta";
  $("wa-box-evolution")?.classList.toggle("hidden", isMeta);
  $("wa-box-meta")?.classList.toggle("hidden", !isMeta);
  const desc = $("wa-provider-desc");
  if (desc) {
    desc.textContent = isMeta
      ? "Integração oficial via Meta WhatsApp Cloud API (token criptografado no servidor)."
      : "Conecte o número da barbearia via Evolution API (QR Code) para ativar o agendamento automático.";
  }
}

$("wa-provider")?.addEventListener("change", atualizarVisibilidadeProvedorWA);

async function carregarStatusWhatsApp() {
  if (state.usuario?.perfil === "barbeiro") return;
  const badge = $("wa-status-badge");
  if (!badge) return;
  try {
    const st = await apiFetch("/whatsapp/status");
    $("wa-prompt").value = st.prompt_sistema || "";

    const cfg = st.provedor_config || {};
    if ($("wa-provider") && cfg.whatsapp_provider) {
      $("wa-provider").value = cfg.whatsapp_provider;
    }
    if ($("wa-meta-phone-id")) $("wa-meta-phone-id").value = cfg.meta_phone_number_id || "";
    if ($("wa-meta-waba-id")) $("wa-meta-waba-id").value = cfg.meta_waba_id || "";
    if ($("wa-meta-template")) $("wa-meta-template").value = cfg.meta_template_lembrete || "";
    if ($("wa-meta-idioma")) $("wa-meta-idioma").value = cfg.meta_template_idioma || "pt_BR";
    if ($("wa-meta-webhook-url") && cfg.meta_webhook_url) {
      $("wa-meta-webhook-url").textContent = cfg.meta_webhook_url;
    }
    if ($("wa-meta-token")) $("wa-meta-token").value = "";
    if ($("wa-meta-token-hint")) {
      $("wa-meta-token-hint").textContent = cfg.meta_token_configurado
        ? `(salvo: ${cfg.meta_token_mascarado || "****"})`
        : "(não configurado)";
    }

    atualizarVisibilidadeProvedorWA();

    if (st.conectado) {
      const sufixo = st.provider === "meta"
        ? ` (Meta${st.display_phone_number ? " · " + st.display_phone_number : ""})`
        : " (Evolution)";
      badge.textContent = "Conectado" + sufixo;
      badge.className = "badge badge-concluido";
      $("wa-qr-box")?.classList.add("hidden");
    } else {
      badge.textContent = st.estado || "Desconectado";
      badge.className = "badge badge-cancelado";
    }
  } catch (err) {
    badge.textContent = "Offline";
    badge.className = "badge badge-faltou";
  }
}

$("btn-wa-status")?.addEventListener("click", carregarStatusWhatsApp);
$("btn-wa-status-meta")?.addEventListener("click", carregarStatusWhatsApp);

$("btn-wa-salvar-provedor")?.addEventListener("click", async () => {
  try {
    const prov = $("wa-provider")?.value || "evolution";
    const body = {
      whatsapp_provider: prov,
      meta_phone_number_id: $("wa-meta-phone-id")?.value.trim() || null,
      meta_waba_id: $("wa-meta-waba-id")?.value.trim() || null,
      meta_template_lembrete: $("wa-meta-template")?.value.trim() || null,
      meta_template_idioma: $("wa-meta-idioma")?.value.trim() || "pt_BR",
    };
    const tokenNovo = $("wa-meta-token")?.value.trim();
    if (tokenNovo) {
      body.meta_access_token = tokenNovo;
    }
    await apiFetch("/whatsapp/provedor", { method: "PUT", body });
    showToast(`Provedor salvo (${prov === "meta" ? "Meta Cloud API" : "Evolution API"}).`);
    await carregarStatusWhatsApp();
  } catch (err) {
    showToast(err.message, true);
  }
});

$("btn-wa-testar-meta")?.addEventListener("click", async () => {
  try {
    showToast("Validando credenciais na Meta Cloud API...");
    const resp = await apiFetch("/whatsapp/conectar", { method: "POST" });
    if (resp.conectado) {
      showToast(`Meta conectada: ${resp.verified_name || resp.display_phone_number || "OK"}`);
    }
    await carregarStatusWhatsApp();
  } catch (err) {
    showToast(err.message, true);
  }
});

$("btn-wa-conectar")?.addEventListener("click", async () => {
  try {
    showToast("Solicitando QR Code à Evolution API...");
    const resp = await apiFetch("/whatsapp/conectar", { method: "POST" });
    if (resp.conectado) {
      showToast("WhatsApp já está conectado!");
      await carregarStatusWhatsApp();
      return;
    }
    if (resp.qrcode_base64) {
      const src = resp.qrcode_base64.startsWith("data:")
        ? resp.qrcode_base64
        : `data:image/png;base64,${resp.qrcode_base64}`;
      $("wa-qr-img").src = src;
      $("wa-qr-box").classList.remove("hidden");
      showToast("QR Code gerado! Escaneie com o WhatsApp da barbearia.");
    } else {
      showToast("Instância pronta, clique em Status ou tente novamente em 3s.");
    }
  } catch (err) {
    showToast(err.message, true);
  }
});

$("btn-wa-desconectar")?.addEventListener("click", async () => {
  try {
    await apiFetch("/whatsapp/desconectar", { method: "DELETE" });
    $("wa-qr-box")?.classList.add("hidden");
    showToast("WhatsApp desconectado.");
    await carregarStatusWhatsApp();
  } catch (err) {
    showToast(err.message, true);
  }
});

$("btn-salvar-prompt")?.addEventListener("click", async () => {
  try {
    await apiFetch("/whatsapp/prompt", {
      method: "PUT",
      body: { prompt_sistema: $("wa-prompt").value },
    });
    showToast("Regras do atendente IA salvas.");
  } catch (err) {
    showToast(err.message, true);
  }
});

$("btn-wa-pausar")?.addEventListener("click", async () => {
  const tel = $("wa-tel-humano")?.value.trim();
  if (!tel) return showToast("Informe o telefone do cliente para pausar a IA.", true);
  try {
    await apiFetch("/whatsapp/pausar", { method: "POST", body: { telefone: tel, minutos: 30 } });
    showToast(`IA pausada por 30 min para ${tel}.`);
  } catch (err) {
    showToast(err.message, true);
  }
});

$("btn-wa-retomar")?.addEventListener("click", async () => {
  const tel = $("wa-tel-humano")?.value.trim();
  if (!tel) return showToast("Informe o telefone do cliente para retomar a IA.", true);
  try {
    await apiFetch("/whatsapp/retomar", { method: "POST", body: { telefone: tel } });
    showToast(`IA retomada para ${tel}.`);
  } catch (err) {
    showToast(err.message, true);
  }
});

function adicionarBolhaSimulador(autor, texto) {
  const log = $("sim-chat-log");
  const cor = autor === "Você" ? "var(--sky)" : "var(--amber)";
  log.insertAdjacentHTML(
    "beforeend",
    `<div class="mini-item" style="flex-direction:column;align-items:flex-start;gap:4px;">
      <strong style="color:${cor};font-size:0.78rem;">${esc(autor)}</strong>
      <div style="white-space:pre-wrap;">${formatarTextoWhatsApp(texto)}</div>
    </div>`
  );
  log.scrollTop = log.scrollHeight;
}

$("form-simulador")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const msg = $("sim-msg").value.trim();
  if (!msg) return;
  $("sim-msg").value = "";
  adicionarBolhaSimulador("Você", msg);
  try {
    const resp = await apiFetch("/agente/simular", {
      method: "POST",
      body: {
        telefone: $("sim-telefone").value.trim() || "31999990001",
        nome_contato: $("sim-nome").value.trim() || "Cliente Teste",
        mensagem: msg,
      },
    });
    adicionarBolhaSimulador("Barber AI", resp.resposta);
  } catch (err) {
    adicionarBolhaSimulador("Erro", err.message);
  }
});

$("btn-sim-limpar")?.addEventListener("click", async () => {
  try {
    const tel = encodeURIComponent($("sim-telefone").value.trim() || "31999990001");
    await apiFetch(`/agente/simular?telefone=${tel}`, { method: "DELETE" });
    $("sim-chat-log").innerHTML = "";
    showToast("Conversa de teste limpa.");
  } catch (err) {
    showToast(err.message, true);
  }
});


window.excluirBarbeiro = async (id) => {
  const ok = confirm(
    "Tem certeza que deseja excluir este barbeiro? Ele sairá da agenda e do WhatsApp, mas o histórico de cortes concluídos será mantido nos relatórios."
  );
  if (!ok) return;
  try {
    await apiFetch(`/barbeiros/${id}`, { method: "DELETE" });
    if (state.filtroBarbeiroId === id) {
      state.filtroBarbeiroId = null;
    }
    showToast("Barbeiro removido com sucesso.");
    await recarregarCatalogos();
    await carregarAgenda();
  } catch (err) {
    showToast(err.message, true);
  }
};


window.excluirServico = async (id) => {
  const ok = confirm(
    "Tem certeza que deseja excluir este serviço? Ele sairá do agendamento e do WhatsApp, mas o histórico financeiro será mantido nos relatórios."
  );
  if (!ok) return;
  try {
    await apiFetch(`/servicos/${id}`, { method: "DELETE" });
    showToast("Serviço removido com sucesso.");
    await recarregarCatalogos();
  } catch (err) {
    showToast(err.message, true);
  }
};


// ---------- RELATÓRIOS ----------
let relatoriosInicializado = false;

function formatarDataBR(iso) {
  if (!iso) return "";
  const [a, m, d] = iso.split("-");
  return `${d}/${m}/${a}`;
}

function aplicarPresetRelatorio(preset) {
  const hoje = new Date();
  let ini = new Date(hoje.getFullYear(), hoje.getMonth(), hoje.getDate());
  let fim = new Date(hoje.getFullYear(), hoje.getMonth(), hoje.getDate());

  if (preset === "7dias") {
    ini = new Date(hoje.getFullYear(), hoje.getMonth(), hoje.getDate() - 6);
  } else if (preset === "mes") {
    ini = new Date(hoje.getFullYear(), hoje.getMonth(), 1);
    fim = new Date(hoje.getFullYear(), hoje.getMonth() + 1, 0);
  } else if (preset === "mes_passado") {
    ini = new Date(hoje.getFullYear(), hoje.getMonth() - 1, 1);
    fim = new Date(hoje.getFullYear(), hoje.getMonth(), 0);
  }

  const toISO = (dt) =>
    `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, "0")}-${String(dt.getDate()).padStart(2, "0")}`;

  $("rel-inicio").value = toISO(ini);
  $("rel-fim").value = toISO(fim);

  document.querySelectorAll("#rel-presets .chip").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.preset === preset);
  });
}

function sincronizarFiltroBarbeiroRelatorio() {
  const wrap = $("rel-barbeiro-wrap");
  const sel = $("rel-barbeiro");
  if (!wrap || !sel) return;

  if (state.usuario?.perfil === "barbeiro") {
    wrap.classList.add("hidden");
    return;
  }

  wrap.classList.remove("hidden");
  const atual = sel.value;
  sel.innerHTML =
    `<option value="">Todos os barbeiros</option>` +
    state.barbeiros
      .map((b) => `<option value="${b.id}">${esc(b.nome)}</option>`)
      .join("");
  if (atual && state.barbeiros.some((b) => String(b.id) === atual)) {
    sel.value = atual;
  }
}

async function carregarRelatorios() {
  if (!relatoriosInicializado) {
    aplicarPresetRelatorio("mes");
    relatoriosInicializado = true;
  }
  sincronizarFiltroBarbeiroRelatorio();

  const ini = $("rel-inicio").value;
  const fim = $("rel-fim").value;
  if (!ini || !fim) return;

  const barbId = state.usuario?.perfil === "barbeiro" ? "" : $("rel-barbeiro").value;
  const qBarb = barbId ? `&barbeiro_id=${barbId}` : "";

  try {
    const dados = await apiFetch(`/relatorios/resumo?data_inicio=${ini}&data_fim=${fim}${qBarb}`);
    renderRelatorios(dados);
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderRelatorios(dados) {
  const r = dados.resumo;
  $("rel-periodo-label").textContent = `${formatarDataBR(dados.periodo.data_inicio)} até ${formatarDataBR(dados.periodo.data_fim)}`;

  $("rel-kpi-faturado").textContent = formatarMoeda(r.faturamento_concluido);
  $("rel-kpi-previsto").textContent = `Previsto no período: ${formatarMoeda(r.faturamento_previsto)}`;
  $("rel-kpi-concluidos").textContent = `${r.concluidos} concluídos`;
  $("rel-kpi-confirmados").textContent = `${r.confirmados} confirmados • ${r.total_agendamentos} no total`;
  $("rel-kpi-ticket").textContent = formatarMoeda(r.ticket_medio);
  $("rel-kpi-perdas").textContent = `${r.cancelados + r.faltas} (${r.taxa_perda_pct}%)`;
  $("rel-kpi-perda-valor").textContent = `${r.cancelados} canc. • ${r.faltas} faltas • ${formatarMoeda(r.valor_perdido)}`;

  // Origens (WhatsApp vs Balcão)
  const totalOrig = Math.max(1, dados.origens.whatsapp.quantidade + dados.origens.balcao.quantidade);
  const pctWa = Math.round((dados.origens.whatsapp.quantidade / totalOrig) * 100);
  const pctBalcao = Math.round((dados.origens.balcao.quantidade / totalOrig) * 100);

  $("rel-origens").innerHTML = `
    <div class="rel-row">
      <div class="rel-row-head">
        <span><span class="badge badge-whatsapp">WhatsApp IA</span> <strong>${dados.origens.whatsapp.quantidade}</strong> agendamentos (${pctWa}%)</span>
        <strong class="text-emerald">${formatarMoeda(dados.origens.whatsapp.faturamento)}</strong>
      </div>
      <div class="bar-track"><div class="bar-fill bar-fill-emerald" style="width:${pctWa}%"></div></div>
      <div class="muted">${dados.origens.whatsapp.concluidos} concluídos via atendimento automático</div>
    </div>
    <div class="rel-row">
      <div class="rel-row-head">
        <span><span class="badge badge-balcao">Balcão</span> <strong>${dados.origens.balcao.quantidade}</strong> agendamentos (${pctBalcao}%)</span>
        <strong style="color:var(--sky);">${formatarMoeda(dados.origens.balcao.faturamento)}</strong>
      </div>
      <div class="bar-track"><div class="bar-fill bar-fill-sky" style="width:${pctBalcao}%"></div></div>
      <div class="muted">${dados.origens.balcao.concluidos} concluídos via encaixe manual</div>
    </div>
  `;

  // Produção por Barbeiro
  const elBarb = $("rel-barbeiros");
  if (!dados.por_barbeiro.length) {
    elBarb.innerHTML = `<div class="empty-state">Sem dados de barbeiros no período.</div>`;
  } else {
    const maxFatB = Math.max(1, ...dados.por_barbeiro.map((b) => b.faturamento_concluido));
    elBarb.innerHTML = dados.por_barbeiro
      .map((b) => {
        const pct = Math.round((b.faturamento_concluido / maxFatB) * 100);
        const tagInativo = b.ativo ? "" : ` <span class="muted">(inativo)</span>`;
        return `
          <div class="rel-row">
            <div class="rel-row-head">
              <strong>${esc(b.barbeiro_nome)}${tagInativo}</strong>
              <strong class="text-amber">${formatarMoeda(b.faturamento_concluido)}</strong>
            </div>
            <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
            <div class="muted">
              ${b.concluidos} concluídos • ${b.confirmados} confirmados • ${b.cancelados} cancelados • ${b.faltas} faltas
            </div>
          </div>`;
      })
      .join("");
  }

  // Serviços Realizados & Cancelados
  const elSrv = $("rel-servicos");
  if (!dados.por_servico.length) {
    elSrv.innerHTML = `<div class="empty-state">Nenhum serviço registrado neste período.</div>`;
  } else {
    const maxQtdS = Math.max(1, ...dados.por_servico.map((s) => s.total));
    elSrv.innerHTML = dados.por_servico
      .map((s) => {
        const pct = Math.round((s.total / maxQtdS) * 100);
        const tagInativo = s.ativo ? "" : ` <span class="muted">(inativo)</span>`;
        return `
          <div class="rel-row">
            <div class="rel-row-head">
              <strong>${esc(s.servico_nome)}${tagInativo}</strong>
              <strong class="text-amber">${formatarMoeda(s.faturamento_concluido)}</strong>
            </div>
            <div class="bar-track"><div class="bar-fill bar-fill-emerald" style="width:${pct}%"></div></div>
            <div class="muted">
              ${s.concluidos} realizados • ${s.confirmados} confirmados • ${s.cancelados} cancelados • ${s.faltas} faltas
            </div>
          </div>`;
      })
      .join("");
  }

  // Cancelamentos e Faltas
  const elOc = $("rel-ocorrencias");
  $("rel-ocorrencias-count").textContent = `${dados.ocorrencias.length} registro(s)`;
  if (!dados.ocorrencias.length) {
    elOc.innerHTML = `<div class="empty-state">Nenhum cancelamento ou falta neste período.</div>`;
  } else {
    elOc.innerHTML = dados.ocorrencias
      .map(
        (o) => `
        <div class="mini-item">
          <div>
            <strong>${formatarDataBR(o.data)} às ${esc(o.hora_inicio)}</strong> • ${esc(o.cliente_nome)}
            <div class="muted">${esc(o.servico_nome)} • ${esc(o.barbeiro_nome)} • ${formatarMoeda(o.preco_cobrado)}</div>
          </div>
          <div class="badges-row">
            <span class="badge badge-${esc(o.origem)}">${esc(o.origem)}</span>
            <span class="badge badge-${esc(o.status)}">${esc(o.status)}</span>
          </div>
        </div>`
      )
      .join("");
  }
}

document.querySelectorAll("#rel-presets .chip").forEach((btn) => {
  btn.addEventListener("click", () => {
    aplicarPresetRelatorio(btn.dataset.preset);
    carregarRelatorios();
  });
});

$("btn-rel-aplicar")?.addEventListener("click", () => {
  document.querySelectorAll("#rel-presets .chip").forEach((b) => b.classList.remove("active"));
  carregarRelatorios();
});

$("rel-barbeiro")?.addEventListener("change", carregarRelatorios);

$("superadmin-barbearia-select")?.addEventListener("change", () => {
  if ($("tab-relatorios")?.classList.contains("active")) {
    setTimeout(carregarRelatorios, 200);
  }
});


// ---------- SUPER ADMIN: GESTÃO DE BARBEARIAS (ATIVAR / SUSPENDER) ----------
async function carregarBarbeariasSuperAdmin() {
  if (state.usuario?.perfil !== "superadmin") return;
  try {
    state.barbearias = await apiFetch("/superadmin/barbearias");
    const sel = $("superadmin-barbearia-select");
    const existeAtual = state.barbearias.some((b) => b.id === state.barbeariaId);
    if (!existeAtual) {
      state.barbeariaId = state.barbearias[0]?.id || null;
    }

    sel.innerHTML = state.barbearias
      .map(
        (b) =>
          `<option value="${b.id}">${esc(b.nome)}${b.ativa ? "" : " (Suspensa)"}</option>`
      )
      .join("");
    if (state.barbeariaId) {
      sel.value = String(state.barbeariaId);
    }
    sel.classList.remove("hidden");

    renderListaBarbeariasSuperAdmin();
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderListaBarbeariasSuperAdmin() {
  const el = $("lista-superadmin-barbearias");
  const resumo = $("sa-resumo-barbearias");
  if (!el) return;

  const ativas = state.barbearias.filter((b) => b.ativa).length;
  const suspensas = state.barbearias.length - ativas;
  if (resumo) {
    resumo.textContent = `${state.barbearias.length} cadastrada(s) • ${ativas} ativa(s) • ${suspensas} suspensa(s)`;
  }

  if (!state.barbearias.length) {
    el.innerHTML = `<div class="empty-state">Nenhuma barbearia cadastrada ainda.</div>`;
    return;
  }

  el.innerHTML = state.barbearias
    .map((b) => {
      const selecionada = b.id === state.barbeariaId;
      const badge = b.ativa
        ? `<span class="badge badge-concluido">Ativa</span>`
        : `<span class="badge badge-faltou">Suspensa</span>`;
      const btnStatus = b.ativa
        ? `<button type="button" class="btn btn-danger btn-sm" onclick="alternarStatusBarbearia(${b.id}, false)">Suspender</button>`
        : `<button type="button" class="btn btn-ok btn-sm" onclick="alternarStatusBarbearia(${b.id}, true)">Ativar</button>`;
      const btnExcluir = b.ativa
        ? ""
        : `<button type="button" class="btn btn-danger btn-sm" onclick="excluirBarbeariaSuperAdmin(${b.id})">Excluir</button>`;
      const btnFoco = selecionada
        ? `<span class="badge badge-confirmado">Em foco</span>`
        : `<button type="button" class="btn btn-ghost btn-sm" onclick="selecionarBarbeariaSuperAdmin(${b.id})">Acessar</button>`;

      const donoInfo = b.dono_email
        ? `Dono: ${esc(b.dono_nome || "")} (${esc(b.dono_email)})`
        : "Sem dono vinculado";

      return `
        <div class="mini-item" style="align-items:flex-start;flex-wrap:wrap;gap:12px;">
          <div style="flex:1;min-width:210px;">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <strong>${esc(b.nome)}</strong>
              ${badge}
            </div>
            <div class="muted">Slug: ${esc(b.slug)} • ${b.barbeiros_ativos} barbeiro(s) • ${b.total_agendamentos} agendamento(s)</div>
            <div class="muted">${donoInfo}${b.telefone ? ` • ${esc(b.telefone)}` : ""}</div>
          </div>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;justify-content:flex-end;">
            ${btnFoco}
            ${btnStatus}
            ${btnExcluir}
          </div>
        </div>`;
    })
    .join("");
}

window.selecionarBarbeariaSuperAdmin = async (id) => {
  state.barbeariaId = Number(id);
  state.filtroBarbeiroId = null;
  const sel = $("superadmin-barbearia-select");
  if (sel) sel.value = String(state.barbeariaId);
  renderListaBarbeariasSuperAdmin();
  await recarregarCatalogos();
  await Promise.all([carregarAgenda(), carregarStatusWhatsApp()]);
  showToast("Barbearia selecionada no painel.");
};

window.alternarStatusBarbearia = async (id, ativar) => {
  const alvo = state.barbearias.find((b) => b.id === id);
  const nome = alvo ? alvo.nome : `#${id}`;
  const msgConfirm = ativar
    ? `Reativar a barbearia "${nome}"? O painel, o agente no WhatsApp e os lembretes voltarão a funcionar imediatamente.`
    : `Suspender a barbearia "${nome}" por inadimplência? O dono, os barbeiros, o agente no WhatsApp e os lembretes serão bloqueados na hora.`;

  if (!confirm(msgConfirm)) return;

  try {
    await apiFetch(`/superadmin/barbearias/${id}/status`, {
      method: "PATCH",
      body: { ativa: ativar },
    });
    showToast(
      ativar
        ? `Barbearia "${nome}" reativada com sucesso.`
        : `Barbearia "${nome}" suspensa com sucesso.`
    );
    await carregarBarbeariasSuperAdmin();
  } catch (err) {
    showToast(err.message, true);
  }
};

window.excluirBarbeariaSuperAdmin = async (id) => {
  const alvo = state.barbearias.find((b) => b.id === id);
  if (!alvo) return;

  if (alvo.ativa) {
    showToast("Suspenda a barbearia antes de excluí-la definitivamente.", true);
    return;
  }

  const digitado = prompt(
    `ATENÇÃO: exclusão DEFINITIVA de "${alvo.nome}".\n\n` +
      `Todos os barbeiros, serviços, clientes, agendamentos, usuários e a instância do WhatsApp serão removidos permanentemente.\n\n` +
      `Para confirmar, digite o slug exato da barbearia:\n${alvo.slug}`
  );
  if (digitado === null) return;

  if (digitado.trim().toLowerCase() !== String(alvo.slug || "").trim().toLowerCase()) {
    showToast(`Slug incorreto. Exclusão cancelada (esperado: ${alvo.slug}).`, true);
    return;
  }

  const eraFoco = state.barbeariaId === id;
  try {
    await apiFetch(
      `/superadmin/barbearias/${id}?confirmar_slug=${encodeURIComponent(digitado.trim())}`,
      { method: "DELETE" }
    );
    showToast(`Barbearia "${alvo.nome}" excluída definitivamente.`);
    if (eraFoco) {
      state.barbeariaId = null;
      state.filtroBarbeiroId = null;
    }
    await carregarBarbeariasSuperAdmin();
    if (eraFoco && state.barbeariaId) {
      await recarregarCatalogos();
      await Promise.all([carregarAgenda(), carregarStatusWhatsApp()]);
    }
  } catch (err) {
    showToast(err.message, true);
  }
};

$("btn-sa-atualizar-barbearias")?.addEventListener("click", carregarBarbeariasSuperAdmin);

$("superadmin-barbearia-select")?.addEventListener("change", () => {
  renderListaBarbeariasSuperAdmin();
});


// ---------- PENDÊNCIAS SEM BAIXA (DIAS ANTERIORES) ----------
let pendenciasAberto = false;

function _formatarDataCurta(iso) {
  if (!iso) return "";
  const [a, m, d] = iso.split("-");
  return `${d}/${m}/${a}`;
}

async function carregarPendenciasAgenda() {
  const banner = $("banner-pendencias");
  if (!banner) return;

  const qBarb = state.filtroBarbeiroId ? `?barbeiro_id=${state.filtroBarbeiroId}` : "";
  try {
    const dados = await apiFetch(`/pendencias-agenda${qBarb}`);
    renderPendenciasAgenda(dados);
  } catch {
    banner.classList.add("hidden");
  }
}

function renderPendenciasAgenda(dados) {
  const banner = $("banner-pendencias");
  const lista = $("lista-pendencias");
  const btnToggle = $("btn-toggle-pendencias");

  if (!dados || !dados.total) {
    pendenciasAberto = false;
    banner.classList.add("hidden");
    lista.classList.add("hidden");
    lista.innerHTML = "";
    return;
  }

  banner.classList.remove("hidden");
  const singular = dados.total === 1;
  $("pendencias-titulo").textContent = singular
    ? "1 atendimento anterior aguardando baixa"
    : `${dados.total} atendimentos anteriores aguardando baixa`;
  $("pendencias-subtitulo").textContent =
    `Total em aberto: ${formatarMoeda(dados.valor_total)} • Dê baixa para manter os relatórios corretos.`;

  btnToggle.textContent = pendenciasAberto ? "Ocultar" : "Ver pendências";
  lista.classList.toggle("hidden", !pendenciasAberto);

  lista.innerHTML = dados.itens
    .map((ag) => {
      const podeAlterar =
        state.usuario.perfil !== "barbeiro" || state.usuario.barbeiro_id === ag.barbeiro_id;

      const botoes = podeAlterar
        ? `
          <div class="ag-actions" style="border-top:none;padding-top:4px;">
            <button type="button" class="btn btn-ok btn-sm" onclick="alterarStatus(${ag.id}, 'concluido')">✓ Concluir</button>
            <button type="button" class="btn btn-warn btn-sm" onclick="alterarStatus(${ag.id}, 'faltou')">Faltou</button>
            <button type="button" class="btn btn-danger btn-sm" onclick="alterarStatus(${ag.id}, 'cancelado')">Cancelar</button>
            <button type="button" class="btn btn-ghost btn-sm" onclick="irParaDataAgenda('${esc(ag.data)}')">Ver dia</button>
          </div>`
        : "";

      return `
        <div class="mini-item" style="flex-direction:column;align-items:stretch;gap:6px;">
          <div class="ag-top">
            <div>
              <strong>${_formatarDataCurta(ag.data)} • ${esc(ag.hora_inicio)} – ${esc(ag.hora_fim)}</strong>
              <div style="font-weight:700;margin-top:2px;">${esc(ag.cliente_nome)}</div>
              <div class="muted">${esc(ag.servico_nome)} • ${formatarMoeda(ag.preco_cobrado)} • ${esc(ag.barbeiro_nome)}</div>
            </div>
            <span class="badge badge-${esc(ag.origem)}">${esc(ag.origem)}</span>
          </div>
          ${botoes}
        </div>`;
    })
    .join("");
}

window.irParaDataAgenda = (dataIso) => {
  state.dataAtual = dataIso;
  $("agenda-data").value = dataIso;
  $("bl-data").value = dataIso;
  carregarAgenda();
};

$("btn-toggle-pendencias")?.addEventListener("click", () => {
  pendenciasAberto = !pendenciasAberto;
  const lista = $("lista-pendencias");
  const btn = $("btn-toggle-pendencias");
  lista.classList.toggle("hidden", !pendenciasAberto);
  btn.textContent = pendenciasAberto ? "Ocultar" : "Ver pendências";
});


// ---------- AVISO DE CONFIGURAÇÃO INICIAL (PRIMEIROS PASSOS) ----------
function atualizarAvisoConfiguracaoInicial() {
  const banner = $("banner-setup-inicial");
  if (!banner) return;

  if (!state.usuario || (state.usuario.perfil === "superadmin" && !state.barbeariaId)) {
    banner.classList.add("hidden");
    return;
  }

  const qtdBarbeiros = Array.isArray(state.barbeiros) ? state.barbeiros.length : 0;
  const qtdServicos = Array.isArray(state.servicos) ? state.servicos.length : 0;

  if (qtdBarbeiros > 0 && qtdServicos > 0) {
    banner.classList.add("hidden");
    return;
  }

  const titulo = $("setup-titulo");
  const desc = $("setup-descricao");
  const pills = $("setup-pills");
  const btnGestao = $("btn-setup-ir-gestao");
  const ehBarbeiro = state.usuario.perfil === "barbeiro";

  if (qtdBarbeiros === 0 && qtdServicos === 0) {
    titulo.textContent = "Primeiros passos para ativar a barbearia";
    desc.textContent = ehBarbeiro
      ? "A barbearia ainda precisa de barbeiros e serviços cadastrados pelo dono para liberar agendamentos."
      : "Cadastre pelo menos 1 barbeiro e 1 serviço na aba Gestão para o agente no WhatsApp começar a responder e agendar normalmente.";
  } else if (qtdBarbeiros === 0) {
    titulo.textContent = "Falta cadastrar pelo menos 1 barbeiro";
    desc.textContent = ehBarbeiro
      ? "A barbearia ainda não tem barbeiros ativos cadastrados."
      : "Cadastre a equipe na aba Gestão para liberar horários na agenda e no WhatsApp.";
  } else {
    titulo.textContent = "Falta cadastrar pelo menos 1 serviço";
    desc.textContent = ehBarbeiro
      ? "Peça ao dono para cadastrar os serviços e preços na aba Gestão."
      : "Cadastre os serviços (com duração e preço) na aba Gestão para o robô poder informar valores e agendar.";
  }

  pills.innerHTML = `
    <span class="setup-pill ${qtdBarbeiros > 0 ? "setup-pill-ok" : "setup-pill-miss"}">
      ${qtdBarbeiros > 0 ? "✓ Barbeiros cadastrados" : "• Nenhum barbeiro"}
    </span>
    <span class="setup-pill ${qtdServicos > 0 ? "setup-pill-ok" : "setup-pill-miss"}">
      ${qtdServicos > 0 ? "✓ Serviços cadastrados" : "• Nenhum serviço"}
    </span>
  `;

  const jaNaGestao = $("tab-gestao")?.classList.contains("active");
  btnGestao?.classList.toggle("hidden", ehBarbeiro || Boolean(jaNaGestao));

  banner.classList.remove("hidden");
}

if (typeof recarregarCatalogos === "function") {
  const _origRecarregarCatalogos = recarregarCatalogos;
  recarregarCatalogos = async function (...args) {
    const res = await _origRecarregarCatalogos.apply(this, args);
    atualizarAvisoConfiguracaoInicial();
    return res;
  };
}

$("btn-setup-ir-gestao")?.addEventListener("click", () => {
  document.querySelector('.nav-item[data-tab="gestao"]')?.click();
});

document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.addEventListener("click", () => {
    setTimeout(atualizarAvisoConfiguracaoInicial, 0);
  });
});


// ---------- NOTIFICAÇÕES DE CANCELAMENTO NO PAINEL ----------
const _notifsConhecidas = new Set();
let _notifsPrimeiraCarga = true;

async function carregarNotificacoesPainel(modoPolling = false) {
  const banner = $("banner-notificacoes");
  if (!banner) return;

  if (!state.usuario || (state.usuario.perfil === "superadmin" && !state.barbeariaId)) {
    banner.classList.add("hidden");
    return;
  }

  try {
    const dados = await apiFetch("/notificacoes");
    const itens = Array.isArray(dados?.itens) ? dados.itens : [];

    let temNova = false;
    for (const n of itens) {
      if (!_notifsConhecidas.has(n.id)) {
        _notifsConhecidas.add(n.id);
        if (!_notifsPrimeiraCarga) {
          temNova = true;
        }
      }
    }
    _notifsPrimeiraCarga = false;

    renderNotificacoesPainel(itens);

    if (temNova && modoPolling) {
      const ultima = itens[0];
      showToast(
        `Cancelamento: ${ultima.cliente_nome} (${ultima.data_br} às ${ultima.hora_inicio})`,
        true
      );
      if ($("tab-agenda")?.classList.contains("active")) {
        carregarAgenda();
      }
    }
  } catch {
    // Silencioso em falhas momentâneas de rede durante polling
  }
}

function renderNotificacoesPainel(itens) {
  const banner = $("banner-notificacoes");
  const lista = $("lista-notificacoes");
  if (!banner || !lista) return;

  if (!itens.length) {
    banner.classList.add("hidden");
    lista.innerHTML = "";
    return;
  }

  banner.classList.remove("hidden");
  $("notif-titulo").textContent =
    itens.length === 1
      ? "1 agendamento cancelado pelo WhatsApp"
      : `${itens.length} agendamentos cancelados pelo WhatsApp`;
  $("notif-subtitulo").textContent = "O horário já foi liberado novamente na agenda.";

  lista.innerHTML = itens
    .map(
      (n) => `
      <div class="mini-item" style="align-items:center;flex-wrap:wrap;gap:10px;">
        <div style="flex:1;min-width:210px;">
          <strong>${esc(n.data_br)} às ${esc(n.hora_inicio)}</strong> • ${esc(n.cliente_nome)}
          <div class="muted">${esc(n.servico_nome)} • Barbeiro: ${esc(n.barbeiro_nome)} • cancelado às ${esc(n.criado_hora)}</div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <button type="button" class="btn btn-ghost btn-sm" onclick="verDiaCancelamento('${esc(n.data)}')">Ver dia</button>
          <button type="button" class="btn btn-ok btn-sm" onclick="marcarNotificacaoLida('${esc(n.id)}')">Ciente</button>
        </div>
      </div>`
    )
    .join("");
}

window.verDiaCancelamento = (dataIso) => {
  document.querySelector('.nav-item[data-tab="agenda"]')?.click();
  if (typeof irParaDataAgenda === "function") {
    irParaDataAgenda(dataIso);
  }
};

window.marcarNotificacaoLida = async (id) => {
  try {
    await apiFetch("/notificacoes/ler", { method: "POST", body: { ids: [id] } });
    await carregarNotificacoesPainel(false);
  } catch (err) {
    showToast(err.message, true);
  }
};

$("btn-notif-limpar-todas")?.addEventListener("click", async () => {
  try {
    await apiFetch("/notificacoes/ler", { method: "POST", body: {} });
    await carregarNotificacoesPainel(false);
  } catch (err) {
    showToast(err.message, true);
  }
});

// ---------- ATUALIZACAO AUTOMATICA + ALERTA SOM E VOZ (HOJE) ----------
const ALERTA_VOZ_STORAGE_KEY = "barber_alerta_voz_ativo";
const INTERVALO_POLLING_MS = 15000;

let _alertaVozAtivo = localStorage.getItem(ALERTA_VOZ_STORAGE_KEY) !== "off";
let _audioCtx = null;
let _escopoHojeAtual = "";
let _idsHojeConhecidos = new Set();
let _hojeInicializado = false;
let _suprimirAlertaAte = 0;
let _cicloPolling = 0;

function atualizarBotaoAlertaVoz() {
  const btn = $("btn-alerta-voz");
  if (!btn) return;
  if (_alertaVozAtivo) {
    btn.textContent = "🔔 Som + Voz: ON";
    btn.style.borderColor = "var(--amber, #f59e0b)";
    btn.style.color = "var(--amber, #f59e0b)";
  } else {
    btn.textContent = "🔇 Som + Voz: OFF";
    btn.style.borderColor = "";
    btn.style.color = "";
  }
}

function destravarAudioNavegador() {
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    if (!_audioCtx) _audioCtx = new AudioCtx();
    if (_audioCtx.state === "suspended") {
      _audioCtx.resume().catch(() => {});
    }
  } catch {
    // Ignora navegadores sem Web Audio API
  }
}

function tocarPlim() {
  try {
    destravarAudioNavegador();
    if (!_audioCtx) return;

    const agora = _audioCtx.currentTime;
    const notas = [
      { freq: 880, inicio: 0, duracao: 0.22 },    // La 5
      { freq: 1318.5, inicio: 0.14, duracao: 0.42 }, // Mi 6 ("plim")
    ];

    for (const n of notas) {
      const osc = _audioCtx.createOscillator();
      const gain = _audioCtx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(n.freq, agora + n.inicio);

      gain.gain.setValueAtTime(0.0001, agora + n.inicio);
      gain.gain.exponentialRampToValueAtTime(0.24, agora + n.inicio + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, agora + n.inicio + n.duracao);

      osc.connect(gain);
      gain.connect(_audioCtx.destination);
      osc.start(agora + n.inicio);
      osc.stop(agora + n.inicio + n.duracao + 0.02);
    }
  } catch {
    // Bloqueio de autoplay antes do primeiro clique na pagina
  }
}

function formatarHoraFalada(horaStr) {
  const [hStr, mStr] = String(horaStr || "").split(":");
  const h = Number(hStr);
  const m = Number(mStr);
  if (Number.isNaN(h)) return horaStr || "";
  const sufixoHora = h === 1 ? "1 hora" : `${h} horas`;
  if (!m) return sufixoHora;
  return `${sufixoHora} e ${m}`;
}

function falarTextoPTBR(texto) {
  try {
    if (!("speechSynthesis" in window)) return;
    const synth = window.speechSynthesis;
    const utter = new SpeechSynthesisUtterance(texto);
    utter.lang = "pt-BR";
    utter.rate = 1.02;
    utter.pitch = 1.0;
    utter.volume = 1.0;

    const vozes = synth.getVoices ? synth.getVoices() : [];
    const vozPt =
      vozes.find((v) => (v.lang || "").toLowerCase().startsWith("pt-br")) ||
      vozes.find((v) => (v.lang || "").toLowerCase().startsWith("pt"));
    if (vozPt) utter.voice = vozPt;

    synth.speak(utter);
  } catch {
    // Navegador sem suporte a sintetizador de voz
  }
}

function anunciarNovoAgendamentoHoje(ag) {
  const cliente = (ag.cliente_nome || "Cliente").trim();
  const hora = ag.hora_inicio || "";
  const barbeiro = (ag.barbeiro_nome || "").trim();

  showToast(`🔔 Novo agendamento hoje às ${hora}: ${cliente}${barbeiro ? ` (${barbeiro})` : ""}`);

  if (!_alertaVozAtivo) return;

  tocarPlim();
  const horaFalada = formatarHoraFalada(hora);
  const trechoBarbeiro =
    barbeiro && state.usuario?.perfil !== "barbeiro" ? `, com ${barbeiro}` : "";
  const frase = `Novo agendamento para hoje às ${horaFalada}, ${cliente}${trechoBarbeiro}.`;
  setTimeout(() => falarTextoPTBR(frase), 480);
}

function _obterChaveEscopoHoje() {
  return `${state.usuario?.id || ""}:${state.barbeariaId || ""}:${hojeLocalISO()}`;
}

function registrarAgendamentoLocal(id) {
  _suprimirAlertaAte = Date.now() + 6000;
  if (id !== undefined && id !== null) {
    _idsHojeConhecidos.add(id);
  }
}

function processarAgendamentosHoje(itens, permitirAlerta = false) {
  const chaveEscopo = _obterChaveEscopoHoje();
  if (chaveEscopo !== _escopoHojeAtual) {
    _escopoHojeAtual = chaveEscopo;
    _idsHojeConhecidos = new Set();
    _hojeInicializado = false;
  }

  const novosConfirmados = [];
  for (const ag of itens || []) {
    if (ag.id === undefined || ag.id === null) continue;
    const jaConhecido = _idsHojeConhecidos.has(ag.id);
    _idsHojeConhecidos.add(ag.id);

    if (
      permitirAlerta &&
      _hojeInicializado &&
      !jaConhecido &&
      ag.status === "confirmado" &&
      Date.now() > _suprimirAlertaAte
    ) {
      novosConfirmados.push(ag);
    }
  }

  _hojeInicializado = true;

  if (novosConfirmados.length) {
    novosConfirmados.forEach((ag, idx) => {
      setTimeout(() => anunciarNovoAgendamentoHoje(ag), idx * 4500);
    });
  }
}

async function verificarNovosAgendamentosHoje(permitirAlerta = true) {
  if (!state.usuario || (state.usuario.perfil === "superadmin" && !state.barbeariaId)) return;
  try {
    const agendaHoje = await apiFetch(`/agendamentos?data=${hojeLocalISO()}`);
    processarAgendamentosHoje(agendaHoje?.itens || [], permitirAlerta);
  } catch {
    // Silencioso em falhas momentaneas de rede
  }
}

async function cicloAtualizacaoAutomatica() {
  if (!state.usuario || (state.usuario.perfil === "superadmin" && !state.barbeariaId)) return;

  const abaAgendaAtiva = $("tab-agenda")?.classList.contains("active");
  const vendoHojeSemFiltro =
    abaAgendaAtiva &&
    state.dataAtual === hojeLocalISO() &&
    (!state.filtroBarbeiroId || state.usuario.perfil === "barbeiro");

  if (abaAgendaAtiva) {
    await carregarAgenda({ silencioso: true });
  }

  if (!vendoHojeSemFiltro) {
    await verificarNovosAgendamentosHoje(true);
  }

  _cicloPolling += 1;
  if (_cicloPolling % 2 === 0 && !document.hidden) {
    carregarNotificacoesPainel(true);
  }
}

$("btn-alerta-voz")?.addEventListener("click", () => {
  _alertaVozAtivo = !_alertaVozAtivo;
  localStorage.setItem(ALERTA_VOZ_STORAGE_KEY, _alertaVozAtivo ? "on" : "off");
  atualizarBotaoAlertaVoz();

  if (_alertaVozAtivo) {
    destravarAudioNavegador();
    tocarPlim();
    setTimeout(() => falarTextoPTBR("Alertas de novos agendamentos ativados."), 480);
    showToast("Som + voz ativados para agendamentos de hoje.");
  } else {
    if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    showToast("Alertas de som e voz silenciados.");
  }
});

// Desbloqueia audio do navegador no primeiro clique em qualquer ponto do painel
document.addEventListener("pointerdown", destravarAudioNavegador, { once: true });
if ("speechSynthesis" in window) {
  window.speechSynthesis.onvoiceschanged = () => window.speechSynthesis.getVoices();
}
atualizarBotaoAlertaVoz();

document.addEventListener("visibilitychange", () => {
  if (!document.hidden && state.usuario && $("tab-agenda")?.classList.contains("active")) {
    carregarAgenda({ silencioso: true });
  }
});

setInterval(cicloAtualizacaoAutomatica, INTERVALO_POLLING_MS);
