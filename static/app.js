const TOKEN_STORAGE_KEY = "workspace_booking_token";

const state = {
  token: localStorage.getItem(TOKEN_STORAGE_KEY) || null,
  user: null,
  rooms: [],
  selectedLocation: "ALL",
  selectedRoomId: null,
  scheduleBookings: [],
  myBookings: [],
  lastIdempotencyKey: null,
  resetEnabled: false,
};

const els = {
  banner: document.getElementById("banner"),
  resetBtn: document.getElementById("resetBtn"),
  authSummary: document.getElementById("authSummary"),
  roomCountBadge: document.getElementById("roomCountBadge"),
  locationFilters: document.getElementById("locationFilters"),
  roomsList: document.getElementById("roomsList"),
  selectedRoomTitle: document.getElementById("selectedRoomTitle"),
  selectedRoomMeta: document.getElementById("selectedRoomMeta"),
  scheduleDate: document.getElementById("scheduleDate"),
  timelineGrid: document.getElementById("timelineGrid"),
  bookingCapacityHint: document.getElementById("bookingCapacityHint"),
  bookingForm: document.getElementById("bookingForm"),
  bookingRoomSelect: document.getElementById("bookingRoomSelect"),
  bookingAttendees: document.getElementById("bookingAttendees"),
  bookingDate: document.getElementById("bookingDate"),
  bookingStart: document.getElementById("bookingStart"),
  bookingEnd: document.getElementById("bookingEnd"),
  bookingIdemKey: document.getElementById("bookingIdemKey"),
  newIdemBtn: document.getElementById("newIdemBtn"),
  reuseIdemBtn: document.getElementById("reuseIdemBtn"),
  includeCancelledToggle: document.getElementById("includeCancelledToggle"),
  myBookingsContainer: document.getElementById("myBookingsContainer"),
  authModal: document.getElementById("authModal"),
  authModalError: document.getElementById("authModalError"),
  tabLogin: document.getElementById("tabLogin"),
  tabRegister: document.getElementById("tabRegister"),
  loginForm: document.getElementById("loginForm"),
  registerForm: document.getElementById("registerForm"),
  loginEmail: document.getElementById("loginEmail"),
  loginPassword: document.getElementById("loginPassword"),
  regName: document.getElementById("regName"),
  regEmail: document.getElementById("regEmail"),
  regPassword: document.getElementById("regPassword"),
  editModal: document.getElementById("editModal"),
  editModalError: document.getElementById("editModalError"),
  editForm: document.getElementById("editForm"),
  editBookingId: document.getElementById("editBookingId"),
  editRoomSelect: document.getElementById("editRoomSelect"),
  editAttendees: document.getElementById("editAttendees"),
  editDate: document.getElementById("editDate"),
  editStart: document.getElementById("editStart"),
  editEnd: document.getElementById("editEnd"),
};

function generateKey() {
  if (window.crypto && typeof window.crypto.randomUUID === "function") {
    return window.crypto.randomUUID();
  }
  return `bk-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
}

function todayUtcDate() {
  return new Date().toISOString().slice(0, 10);
}

function showBanner(message, type = "info") {
  els.banner.textContent = message;
  els.banner.className = `banner ${type}`;
}

function hideBanner() {
  els.banner.className = "banner hidden";
}

function formatUtcTime(isoString) {
  return isoString.slice(11, 16);
}

function formatUtcDateTime(isoString) {
  return `${isoString.slice(0, 10)} ${isoString.slice(11, 16)} UTC`;
}

async function apiFetch(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (state.token) {
    headers.set("Authorization", `Bearer ${state.token}`);
  }
  const response = await fetch(path, { ...options, headers });
  const text = await response.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text };
    }
  }
  return { status: response.status, ok: response.ok, data };
}

function formatErrorDetail(data, fallback) {
  if (!data) return fallback;
  if (typeof data.detail === "string") return data.detail;
  if (Array.isArray(data.detail)) {
    return data.detail.map((item) => item.msg || JSON.stringify(item)).join("; ");
  }
  return fallback;
}

function setSession(token, user) {
  state.token = token;
  state.user = user;
  if (token) {
    localStorage.setItem(TOKEN_STORAGE_KEY, token);
  } else {
    localStorage.removeItem(TOKEN_STORAGE_KEY);
  }
  renderAuthSummary();
}

function openModal(modal) {
  modal.classList.remove("hidden");
}

function closeModal(modal) {
  modal.classList.add("hidden");
}

function renderAuthSummary() {
  els.authSummary.textContent = "";
  if (state.user) {
    const pill = document.createElement("span");
    pill.className = "user-pill";
    pill.textContent = `${state.user.full_name} (${state.user.email})`;

    const logoutBtn = document.createElement("button");
    logoutBtn.type = "button";
    logoutBtn.className = "btn btn-ghost";
    logoutBtn.textContent = "Sign Out";
    logoutBtn.addEventListener("click", handleLogout);

    els.authSummary.append(pill, logoutBtn);
  } else {
    const signInBtn = document.createElement("button");
    signInBtn.type = "button";
    signInBtn.className = "btn btn-primary";
    signInBtn.textContent = "Sign In / Register";
    signInBtn.addEventListener("click", () => {
      els.authModalError.classList.add("hidden");
      openModal(els.authModal);
    });
    els.authSummary.appendChild(signInBtn);
  }
}

function renderLocationFilters() {
  const locations = ["ALL", ...new Set(state.rooms.map((r) => r.location_name))];
  els.locationFilters.textContent = "";

  for (const loc of locations) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `chip ${state.selectedLocation === loc ? "active" : ""}`;
    btn.textContent = loc === "ALL" ? "All Locations" : loc;
    btn.addEventListener("click", () => {
      state.selectedLocation = loc;
      renderLocationFilters();
      renderRooms();
    });
    els.locationFilters.appendChild(btn);
  }
}

function renderRoomSelects() {
  for (const select of [els.bookingRoomSelect, els.editRoomSelect]) {
    const prev = select.value;
    select.textContent = "";
    for (const room of state.rooms) {
      const opt = document.createElement("option");
      opt.value = String(room.id);
      opt.textContent = `${room.name} (${room.location_name}, cap ${room.capacity})`;
      select.appendChild(opt);
    }
    if (prev && state.rooms.some((r) => String(r.id) === prev)) {
      select.value = prev;
    } else if (state.selectedRoomId !== null) {
      select.value = String(state.selectedRoomId);
    }
  }
}

function renderRooms() {
  const filtered =
    state.selectedLocation === "ALL"
      ? state.rooms
      : state.rooms.filter((r) => r.location_name === state.selectedLocation);

  els.roomCountBadge.textContent = `${filtered.length} room${filtered.length === 1 ? "" : "s"}`;
  els.roomsList.textContent = "";

  for (const room of filtered) {
    const card = document.createElement("button");
    card.type = "button";
    card.className = `room-card ${room.id === state.selectedRoomId ? "selected" : ""}`;

    const top = document.createElement("div");
    top.className = "room-card-top";
    const nameSpan = document.createElement("span");
    nameSpan.textContent = room.name;
    const capSpan = document.createElement("span");
    capSpan.className = "badge";
    capSpan.textContent = `Cap ${room.capacity}`;
    top.append(nameSpan, capSpan);

    const meta = document.createElement("div");
    meta.className = "room-card-meta";
    meta.textContent = `${room.location_name} · ${room.location_timezone}`;

    card.append(top, meta);
    card.addEventListener("click", () => selectRoom(room.id));
    els.roomsList.appendChild(card);
  }
}

function getSelectedRoom() {
  return state.rooms.find((r) => r.id === state.selectedRoomId) || null;
}

async function selectRoom(roomId) {
  state.selectedRoomId = roomId;
  els.bookingRoomSelect.value = String(roomId);
  const room = getSelectedRoom();
  if (room) {
    els.selectedRoomTitle.textContent = room.name;
    els.selectedRoomMeta.textContent = `${room.location_name} (${room.location_timezone}) · Capacity ${room.capacity}`;
    els.bookingCapacityHint.textContent = `Max ${room.capacity}`;
  }
  renderRooms();
  await loadRoomSchedule();
}

async function loadRoomSchedule() {
  if (!state.selectedRoomId) return;
  const dateStr = els.scheduleDate.value || todayUtcDate();
  const startFrom = `${dateStr}T00:00:00Z`;
  const endDate = new Date(`${dateStr}T00:00:00Z`);
  endDate.setUTCDate(endDate.getUTCDate() + 1);
  const endTo = endDate.toISOString();

  const res = await apiFetch(
    `/rooms/${state.selectedRoomId}/bookings?start_from=${encodeURIComponent(startFrom)}&end_to=${encodeURIComponent(endTo)}`
  );
  if (!res.ok) {
    showBanner(formatErrorDetail(res.data, "Failed to load room schedule"), "error");
    return;
  }
  state.scheduleBookings = res.data || [];
  renderTimeline(dateStr);
}

function renderTimeline(dateStr) {
  els.timelineGrid.textContent = "";
  for (let hour = 8; hour < 20; hour += 1) {
    const startLabel = `${String(hour).padStart(2, "0")}:00`;
    const endLabel = `${String(hour + 1).padStart(2, "0")}:00`;
    const slotStartMs = Date.parse(`${dateStr}T${startLabel}:00Z`);
    const slotEndMs = Date.parse(`${dateStr}T${endLabel}:00Z`);

    const match = state.scheduleBookings.find((b) => {
      const bStart = Date.parse(b.start_utc);
      const bEnd = Date.parse(b.end_utc);
      return bStart < slotEndMs && bEnd > slotStartMs;
    });

    const slotEl = document.createElement(match ? "div" : "button");
    if (!match) slotEl.type = "button";
    slotEl.className = `slot-card ${match ? "busy" : "free"}`;

    const timeEl = document.createElement("span");
    timeEl.className = "slot-time";
    timeEl.textContent = `${startLabel} – ${endLabel}`;

    const statusEl = document.createElement("div");
    statusEl.className = "slot-status";
    if (match) {
      statusEl.textContent = `${match.user_name} (${formatUtcTime(match.start_utc)}–${formatUtcTime(match.end_utc)})`;
    } else {
      statusEl.textContent = "Available · Click to select";
      slotEl.addEventListener("click", () => {
        els.bookingDate.value = dateStr;
        els.bookingStart.value = startLabel;
        els.bookingEnd.value = endLabel;
        els.bookingRoomSelect.value = String(state.selectedRoomId);
      });
    }

    slotEl.append(timeEl, statusEl);
    els.timelineGrid.appendChild(slotEl);
  }
}

async function loadMyBookings() {
  els.myBookingsContainer.textContent = "";
  if (!state.user) {
    const msg = document.createElement("p");
    msg.className = "muted";
    msg.textContent = "Sign in to view, update, or cancel your bookings.";
    els.myBookingsContainer.appendChild(msg);
    return;
  }

  const includeCancelled = els.includeCancelledToggle.checked;
  const res = await apiFetch(`/bookings/me?include_cancelled=${includeCancelled}`);
  if (!res.ok) {
    if (res.status === 401) {
      setSession(null, null);
      renderAuthSummary();
      await loadMyBookings();
    }
    return;
  }
  state.myBookings = res.data || [];
  renderMyBookings();
}

function renderMyBookings() {
  els.myBookingsContainer.textContent = "";
  if (state.myBookings.length === 0) {
    const empty = document.createElement("p");
    empty.className = "muted";
    empty.textContent = "No bookings yet. Reserve an open slot to get started.";
    els.myBookingsContainer.appendChild(empty);
    return;
  }

  for (const booking of state.myBookings) {
    const card = document.createElement("div");
    card.className = "booking-item";

    const top = document.createElement("div");
    top.className = "booking-item-top";

    const title = document.createElement("strong");
    title.textContent = `#${booking.id} · ${booking.room_name}`;

    const pill = document.createElement("span");
    pill.className = `status-pill ${booking.status.toLowerCase()}`;
    pill.textContent = booking.status;

    top.append(title, pill);

    const details = document.createElement("div");
    details.className = "muted";
    details.textContent = `${formatUtcDateTime(booking.start_utc)} → ${formatUtcTime(booking.end_utc)} UTC · ${booking.attendee_count} attendee${booking.attendee_count === 1 ? "" : "s"}`;

    card.append(top, details);

    if (booking.status === "CONFIRMED") {
      const actions = document.createElement("div");
      actions.className = "booking-actions";

      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "btn btn-sm btn-ghost";
      editBtn.textContent = "Edit";
      editBtn.addEventListener("click", () => openEditModal(booking));

      const cancelBtn = document.createElement("button");
      cancelBtn.type = "button";
      cancelBtn.className = "btn btn-sm btn-danger";
      cancelBtn.textContent = "Cancel";
      cancelBtn.addEventListener("click", () => handleCancelBooking(booking.id));

      actions.append(editBtn, cancelBtn);
      card.appendChild(actions);
    }

    els.myBookingsContainer.appendChild(card);
  }
}

function openEditModal(booking) {
  els.editModalError.classList.add("hidden");
  els.editBookingId.value = String(booking.id);
  els.editRoomSelect.value = String(booking.room_id);
  els.editAttendees.value = String(booking.attendee_count);
  els.editDate.value = booking.start_utc.slice(0, 10);
  els.editStart.value = booking.start_utc.slice(11, 16);
  els.editEnd.value = booking.end_utc.slice(11, 16);
  openModal(els.editModal);
}

async function handleCancelBooking(bookingId) {
  const res = await apiFetch(`/bookings/${bookingId}/cancel`, { method: "POST" });
  if (!res.ok) {
    showBanner(`HTTP ${res.status}: ${formatErrorDetail(res.data, "Cancel failed")}`, "error");
    return;
  }
  showBanner(`Booking #${bookingId} cancelled and slot freed.`, "info");
  await Promise.all([loadRoomSchedule(), loadMyBookings()]);
}

async function handleLogout() {
  if (state.token) {
    await apiFetch("/auth/logout", { method: "POST" });
  }
  setSession(null, null);
  showBanner("Signed out.", "info");
  await loadMyBookings();
}

async function handleAuthSubmit(path, payload) {
  els.authModalError.classList.add("hidden");
  const res = await apiFetch(path, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    els.authModalError.textContent = formatErrorDetail(res.data, "Authentication failed");
    els.authModalError.classList.remove("hidden");
    return;
  }
  setSession(res.data.token, res.data.user);
  closeModal(els.authModal);
  showBanner(`Signed in as ${res.data.user.full_name}.`, "success");
  await loadMyBookings();
}

function bindEvents() {
  document.querySelectorAll("[data-close-modal]").forEach((el) => {
    el.addEventListener("click", () => {
      const target = document.getElementById(el.dataset.closeModal);
      if (target) closeModal(target);
    });
  });

  els.tabLogin.addEventListener("click", () => {
    els.tabLogin.classList.add("active");
    els.tabRegister.classList.remove("active");
    els.loginForm.classList.remove("hidden");
    els.registerForm.classList.add("hidden");
    els.authModalError.classList.add("hidden");
  });

  els.tabRegister.addEventListener("click", () => {
    els.tabRegister.classList.add("active");
    els.tabLogin.classList.remove("active");
    els.registerForm.classList.remove("hidden");
    els.loginForm.classList.add("hidden");
    els.authModalError.classList.add("hidden");
  });

  document.querySelectorAll(".demo-fill").forEach((btn) => {
    btn.addEventListener("click", () => {
      els.loginEmail.value = btn.dataset.email;
      els.loginPassword.value = "password123";
    });
  });

  els.loginForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    await handleAuthSubmit("/auth/login", {
      email: els.loginEmail.value,
      password: els.loginPassword.value,
    });
  });

  els.registerForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    await handleAuthSubmit("/auth/register", {
      full_name: els.regName.value,
      email: els.regEmail.value,
      password: els.regPassword.value,
    });
  });

  els.scheduleDate.addEventListener("change", async () => {
    els.bookingDate.value = els.scheduleDate.value;
    await loadRoomSchedule();
  });

  els.bookingRoomSelect.addEventListener("change", async () => {
    await selectRoom(Number(els.bookingRoomSelect.value));
  });

  els.newIdemBtn.addEventListener("click", () => {
    els.bookingIdemKey.value = generateKey();
  });

  els.reuseIdemBtn.addEventListener("click", () => {
    if (state.lastIdempotencyKey) {
      els.bookingIdemKey.value = state.lastIdempotencyKey;
      showBanner("Reused last idempotency key — submit again to test 200 idempotent replay.", "info");
    } else {
      showBanner("Make one booking first to have a key to reuse.", "info");
    }
  });

  els.bookingForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    hideBanner();
    if (!state.user) {
      els.authModalError.textContent = "Please sign in before creating a booking.";
      els.authModalError.classList.remove("hidden");
      openModal(els.authModal);
      return;
    }

    const roomId = Number(els.bookingRoomSelect.value);
    const dateStr = els.bookingDate.value;
    const idemKey = els.bookingIdemKey.value.trim();
    const payload = {
      room_id: roomId,
      attendee_count: Number(els.bookingAttendees.value),
      start_time: `${dateStr}T${els.bookingStart.value}:00Z`,
      end_time: `${dateStr}T${els.bookingEnd.value}:00Z`,
      idempotency_key: idemKey,
    };

    const res = await apiFetch("/bookings", {
      method: "POST",
      body: JSON.stringify(payload),
    });

    if (!res.ok) {
      showBanner(`HTTP ${res.status}: ${formatErrorDetail(res.data, "Booking failed")}`, "error");
      return;
    }

    state.lastIdempotencyKey = idemKey;
    els.bookingIdemKey.value = generateKey();

    if (res.status === 200) {
      showBanner(`HTTP 200 Idempotent Replay: returned existing booking #${res.data.id}.`, "info");
    } else {
      showBanner(`HTTP 201 Created: booking #${res.data.id} confirmed for ${res.data.room_name}.`, "success");
    }

    if (els.scheduleDate.value !== dateStr) {
      els.scheduleDate.value = dateStr;
    }
    await Promise.all([loadRoomSchedule(), loadMyBookings()]);
  });

  els.editForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    els.editModalError.classList.add("hidden");
    const bookingId = Number(els.editBookingId.value);
    const dateStr = els.editDate.value;
    const payload = {
      room_id: Number(els.editRoomSelect.value),
      attendee_count: Number(els.editAttendees.value),
      start_time: `${dateStr}T${els.editStart.value}:00Z`,
      end_time: `${dateStr}T${els.editEnd.value}:00Z`,
    };

    const res = await apiFetch(`/bookings/${bookingId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      els.editModalError.textContent = `HTTP ${res.status}: ${formatErrorDetail(res.data, "Update failed")}`;
      els.editModalError.classList.remove("hidden");
      return;
    }

    closeModal(els.editModal);
    showBanner(`Booking #${bookingId} updated.`, "success");
    await Promise.all([loadRoomSchedule(), loadMyBookings()]);
  });

  els.includeCancelledToggle.addEventListener("change", loadMyBookings);

  els.resetBtn.addEventListener("click", async () => {
    const res = await apiFetch("/reset", { method: "POST" });
    if (!res.ok) {
      showBanner(`HTTP ${res.status}: ${formatErrorDetail(res.data, "Reset failed")}`, "error");
      return;
    }
    setSession(null, null);
    state.lastIdempotencyKey = null;
    els.bookingIdemKey.value = generateKey();
    showBanner("Database reset to initial seeded state. Demo sessions cleared.", "info");
    await Promise.all([loadRoomSchedule(), loadMyBookings()]);
  });
}

async function init() {
  const today = todayUtcDate();
  els.scheduleDate.value = today;
  els.bookingDate.value = today;
  els.bookingIdemKey.value = generateKey();
  bindEvents();

  const [configRes, roomsRes] = await Promise.all([
    apiFetch("/config"),
    apiFetch("/rooms"),
  ]);

  if (configRes.ok && configRes.data?.reset_enabled) {
    state.resetEnabled = true;
    els.resetBtn.classList.remove("hidden");
  }

  if (roomsRes.ok && Array.isArray(roomsRes.data)) {
    state.rooms = roomsRes.data;
    renderLocationFilters();
    renderRoomSelects();
    if (state.rooms.length > 0) {
      await selectRoom(state.rooms[0].id);
    }
  }

  if (state.token) {
    const meRes = await apiFetch("/auth/me");
    if (meRes.ok) {
      state.user = meRes.data;
    } else {
      setSession(null, null);
    }
  }
  renderAuthSummary();
  await loadMyBookings();
}

init();
