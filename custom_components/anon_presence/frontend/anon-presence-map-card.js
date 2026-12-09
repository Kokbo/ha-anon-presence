/*
 * Anonymous BLE Presence: proxy map card.
 *
 * Draws Home Assistant, the Bluetooth proxies and every phone-like device the
 * integration tracks, with a line from each device to every proxy that hears
 * it. The line to the proxy the device counts for is drawn thick. Devices are
 * shown by number and kind, never by address. Proxies and devices of one room
 * are drawn inside a shaded room area; rooms learned from signal patterns
 * (without a proxy of their own) get a dashed one.
 *
 * Drag to pan; zoom with the buttons or Ctrl + scroll. Click a node to
 * highlight what it is connected to; click it again, click the background
 * or press Escape to clear.
 *
 * The data comes from the admin-only `anon_presence/map` websocket command,
 * fetched every few seconds while the card is on screen. Plain JavaScript:
 * no dependencies and no build step.
 *
 *   type: custom:anon-presence-map-card
 *   title: BLE devices    # optional
 *   height: 500           # optional, pixels
 *   refresh: 5            # optional, seconds (at least 2)
 *   show_left: true       # optional, also draw devices that have left
 *   group_rooms: true     # optional, draw room areas
 *
 * Nodes and labels keep the same size on screen at every zoom level.
 */

(() => {
  const TAG = "anon-presence-map-card";
  if (customElements.get(TAG)) {
    return;
  }

  const SVG_NS = "http://www.w3.org/2000/svg";

  const STATUS = {
    visitor: { label: "Visitor", color: "#fb8c00" },
    household: { label: "Household", color: "#26a69a" },
    waiting: { label: "Waiting", color: "#fdd835" },
    stationary: { label: "Stationary", color: "#8d6e63" },
    left: { label: "Left", color: "#757575" },
  };
  const TYPE_NAMES = {
    apple: "Apple",
    samsung: "Samsung",
    android: "Android",
    other: "Other",
  };
  const PROXY_COLOR = "#00bcd4";
  const PROXY_NO_ROOM_COLOR = "#9e9e9e";
  const ROOM_COLOR = "#7e57c2";
  // Muted tints, one per room (cycled when there are more rooms).
  const ROOM_TINTS = ["#7e57c2", "#43a047", "#1e88e5", "#e53935", "#fdd835", "#8e24aa", "#00897b", "#f4511e"];

  // Repulsion per node kind: the hub and proxies push harder, so they
  // spread out and the devices cluster around them.
  const CHARGE = { hub: 6, proxy: 5, room: 4, device: 1.4 };

  // A pointer that moves less than this (pixels) clicks instead of pans.
  const CLICK_SLOP = 4;
  const ZOOM_STEP = 1.25;

  /** A number in [0, 1) derived from a string, for repeatable layouts. */
  function unit(text) {
    let hash = 2166136261;
    for (let i = 0; i < text.length; i += 1) {
      hash ^= text.charCodeAt(i);
      hash = Math.imul(hash, 16777619);
    }
    return (hash >>> 0) / 4294967296;
  }

  /** Stronger signal, shorter line: -45 dBm is 70 px, -95 dBm is 270 px. */
  function linkLength(rssi) {
    const clamped = Math.min(-45, Math.max(-95, rssi));
    return 70 + (-45 - clamped) * 4;
  }

  /** Weak signals fade: -45 dBm is 0.6 opaque, -95 dBm 0.12. */
  function linkOpacity(rssi) {
    const clamped = Math.min(-45, Math.max(-95, rssi));
    return 0.12 + ((clamped + 95) / 50) * 0.48;
  }

  function svg(name, attributes = {}, parent = undefined) {
    const element = document.createElementNS(SVG_NS, name);
    for (const [key, value] of Object.entries(attributes)) {
      element.setAttribute(key, String(value));
    }
    if (parent) {
      parent.appendChild(element);
    }
    return element;
  }

  function html(name, className, parent, text = undefined) {
    const element = document.createElement(name);
    if (className) {
      element.className = className;
    }
    if (text !== undefined) {
      element.textContent = text;
    }
    parent.appendChild(element);
    return element;
  }

  function deviceName(device) {
    const number = device.id === null ? "new" : `#${device.id}`;
    const name = `${number} ${TYPE_NAMES[device.type] ?? device.type}`;
    return device.identity ? `${name} · ${device.identity}` : name;
  }

  const EDITOR_LABELS = {
    title: "Title",
    height: "Height",
    refresh: "Refresh every",
    show_left: "Show devices that have left",
    group_rooms: "Draw room areas",
  };

  function deviceDetail(device) {
    const counted = device.status === "visitor" || device.status === "household";
    if (device.room) {
      return `${device.status} · ${device.room}`;
    }
    return counted ? `${device.status} · no room` : device.status;
  }

  const STYLE = `
    :host { display: block; }
    ha-card { overflow: hidden; }
    .header {
      display: flex; align-items: baseline; justify-content: space-between;
      gap: 8px; padding: 16px 16px 0;
    }
    .title { font-size: 1.25em; color: var(--ha-card-header-color, var(--primary-text-color)); }
    .summary { font-size: 0.9em; color: var(--secondary-text-color); }
    .map { position: relative; }
    svg {
      display: block; width: 100%; cursor: grab; touch-action: none;
      user-select: none; -webkit-user-select: none; outline: none;
    }
    svg.panning { cursor: grabbing; }
    .node { cursor: pointer; transition: opacity 0.15s; }
    .link, .rssi { transition: opacity 0.15s; }
    .message {
      position: absolute; inset: 0; display: flex; align-items: center;
      justify-content: center; padding: 16px; text-align: center;
      color: var(--secondary-text-color); pointer-events: none;
    }
    .controls {
      position: absolute; top: 8px; right: 8px;
      display: flex; flex-direction: column; gap: 4px;
    }
    .controls button {
      width: 30px; height: 30px; padding: 0; border-radius: 8px;
      border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.4));
      background: var(--card-background-color, #fff);
      color: var(--primary-text-color); font: inherit; font-size: 17px;
      line-height: 1; cursor: pointer;
    }
    .controls button:hover { border-color: var(--primary-color, #039be5); }
    text {
      paint-order: stroke; stroke: var(--card-background-color, #fff);
      stroke-width: 3px; stroke-linejoin: round;
    }
    .label { fill: var(--primary-text-color); font-size: 12px; }
    .proxy-label { fill: var(--primary-text-color); font-size: 13px; font-weight: 500; }
    .sub { fill: var(--secondary-text-color); font-size: 11px; }
    .rssi { fill: var(--secondary-text-color); font-size: calc(10px * var(--k, 1)); }
    .room-region { opacity: 0.13; }
    .link { vector-effect: non-scaling-stroke; }
    svg.far .sub, svg.far .rssi { display: none; }
    .rssi.extra { display: none; }
    .hub-link { stroke: var(--primary-color, #039be5); stroke-width: 3; opacity: 0.7; }
    .hears { stroke: var(--secondary-text-color); stroke-width: 1; }
    .node-ring { stroke: var(--card-background-color, #fff); stroke-width: 2; }
    .hub { fill: var(--primary-color, #039be5); }
    .halo { fill: none; stroke: var(--primary-text-color); stroke-width: 2; display: none; }
    .node.selected .halo { display: inline; }
    .has-selection .node:not(.active) { opacity: 0.35; }
    .has-selection .link:not(.active) { opacity: 0.15; }
    .has-selection .rssi:not(.active) { opacity: 0.2; }
    .has-selection .rssi.extra.active { display: inline; }
    .has-selection .hears.active { stroke-opacity: 0.85; stroke-width: 1.5; }
    .details {
      padding: 6px 16px 0; min-height: 2.8em; font-size: 0.9em;
      color: var(--primary-text-color);
    }
    .details .hint { color: var(--secondary-text-color); }
    .details .heading { font-weight: 500; }
    .details .muted { color: var(--secondary-text-color); }
    .legend {
      display: flex; flex-wrap: wrap; justify-content: center; gap: 4px 14px;
      padding: 8px 16px 14px; font-size: 0.85em;
      color: var(--secondary-text-color);
    }
    .legend span { display: inline-flex; align-items: center; gap: 6px; }
    .dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
    .square { width: 12px; height: 12px; border-radius: 3px; display: inline-block; }
    .dot.learned-room { box-sizing: border-box; border: 2px dashed ${ROOM_COLOR}; }
    .line { width: 18px; height: 0; display: inline-block; border-top: 3px solid; }
    .line.dashed { border-top: 2px dashed; }
    .line.thin { border-top: 1px solid; opacity: 0.6; }
  `;

  class AnonPresenceMapCard extends HTMLElement {
    constructor() {
      super();
      this._positions = new Map();
      this._data = undefined;
      this._error = undefined;
      this._timer = undefined;
      this._busy = false;
      this._fitView = undefined;
      this._view = undefined;
      this._userView = false;
      this._selected = undefined;
      this._drag = undefined;
      this._drawn = undefined;
      this._hovering = false;
      this._resize = new ResizeObserver(() => {
        if (this._view) {
          this._applyView();
        }
      });
      this._onVisible = () => {
        if (!document.hidden) {
          this._fetch();
        }
      };
      this.attachShadow({ mode: "open" });
    }

    static getStubConfig() {
      return {};
    }

    /** The card editor: a form Home Assistant draws from this schema. */
    static getConfigForm() {
      return {
        schema: [
          { name: "title", selector: { text: {} } },
          {
            type: "grid",
            name: "",
            schema: [
              {
                name: "height",
                selector: {
                  number: { min: 200, max: 1500, step: 50, mode: "box", unit_of_measurement: "px" },
                },
              },
              {
                name: "refresh",
                selector: {
                  number: { min: 2, max: 60, step: 1, mode: "box", unit_of_measurement: "s" },
                },
              },
            ],
          },
          { name: "show_left", selector: { boolean: {} } },
          { name: "group_rooms", selector: { boolean: {} } },
        ],
        computeLabel: (schema) => EDITOR_LABELS[schema.name],
      };
    }

    setConfig(config) {
      const refresh = Number(config.refresh ?? 5);
      const height = Number(config.height ?? 500);
      if (!Number.isFinite(refresh) || refresh < 2) {
        throw new Error("refresh must be at least 2 seconds");
      }
      if (!Number.isFinite(height) || height < 200) {
        throw new Error("height must be at least 200 pixels");
      }
      this._config = {
        title: config.title ?? "BLE devices",
        refresh,
        height,
        showLeft: config.show_left !== false,
        groupRooms: config.group_rooms !== false,
      };
      this._build();
      this._restart();
    }

    set hass(hass) {
      const first = this._hass === undefined;
      this._hass = hass;
      if (first) {
        this._restart();
      }
    }

    getCardSize() {
      return Math.ceil((this._config?.height ?? 500) / 50) + 3;
    }

    connectedCallback() {
      document.addEventListener("visibilitychange", this._onVisible);
      if (this._svg) {
        this._resize.observe(this._svg);
      }
      this._restart();
    }

    disconnectedCallback() {
      document.removeEventListener("visibilitychange", this._onVisible);
      this._resize.disconnect();
      this._stop();
    }

    _stop() {
      clearInterval(this._timer);
      this._timer = undefined;
    }

    _restart() {
      this._stop();
      if (!this.isConnected || !this._hass || !this._config) {
        return;
      }
      this._fetch();
      this._timer = setInterval(() => this._fetch(), this._config.refresh * 1000);
    }

    async _fetch() {
      if (this._busy || document.hidden || !this._hass) {
        return;
      }
      this._busy = true;
      try {
        this._data = await this._hass.connection.sendMessagePromise({
          type: "anon_presence/map",
        });
        this._error = undefined;
      } catch (err) {
        this._error =
          err && err.code === "unauthorized"
            ? "Only administrators can see the proxy map."
            : (err && err.message) || String(err);
      } finally {
        this._busy = false;
      }
      this._render();
    }

    // -- structure -------------------------------------------------------------

    _build() {
      const root = this.shadowRoot;
      root.textContent = "";
      html("style", undefined, root, STYLE);
      const card = html("ha-card", undefined, root);
      const header = html("div", "header", card);
      html("div", "title", header, this._config.title);
      this._summary = html("div", "summary", header);
      const map = html("div", "map", card);
      this._svg = svg("svg", {
        height: this._config.height,
        role: "img",
        tabindex: 0,
        "aria-label": "Map of Bluetooth proxies and the devices they hear",
      });
      map.appendChild(this._svg);
      this._resize.disconnect();
      this._resize.observe(this._svg);
      this._message = html("div", "message", map);
      const controls = html("div", "controls", map);
      this._button(controls, "+", "Zoom in", () => this._zoom(1 / ZOOM_STEP));
      this._button(controls, "−", "Zoom out", () => this._zoom(ZOOM_STEP));
      this._button(controls, "⤢", "Fit to view", () => this._fit());
      this._details = html("div", "details", card);
      this._legend = html("div", "legend", card);
      this._buildLegend();
      this._listen();
      this._showDetails();
    }

    _button(parent, text, label, action) {
      const button = html("button", undefined, parent, text);
      button.type = "button";
      button.title = label;
      button.setAttribute("aria-label", label);
      button.addEventListener("click", action);
    }

    _buildLegend() {
      const legend = this._legend;
      const entry = (className, color, text) => {
        const item = html("span", undefined, legend);
        const swatch = html("i", className, item);
        if (className.startsWith("line")) {
          swatch.style.borderTopColor = color;
        } else {
          swatch.style.background = color;
        }
        item.append(text);
      };
      entry("square", "var(--primary-color, #039be5)", "Home Assistant");
      entry("dot", PROXY_COLOR, "Proxy");
      entry("dot", PROXY_NO_ROOM_COLOR, "Proxy without room");
      if (this._config.groupRooms) {
        entry("square", `${ROOM_COLOR}55`, "Room");
        entry("dot learned-room", "transparent", "Learned room");
      }
      for (const [status, { label, color }] of Object.entries(STATUS)) {
        if (status !== "left" || this._config.showLeft) {
          entry("dot", color, label);
        }
      }
      entry("line", "var(--secondary-text-color)", "Counts here");
      entry("line dashed", "var(--secondary-text-color)", "Nearest, no room");
      entry("line thin", "var(--secondary-text-color)", "Also hears it");
    }

    // -- pan, zoom and selection --------------------------------------------

    _listen() {
      const view = this._svg;
      // While a mouse is over the map, nodes stay where they are, so they do
      // not move away from under the pointer.
      view.addEventListener("pointerenter", (event) => {
        this._hovering = event.pointerType !== "touch";
      });
      view.addEventListener("pointerleave", () => {
        this._hovering = false;
      });
      view.addEventListener("pointerdown", (event) => {
        if (event.button !== 0 || !this._view) {
          return;
        }
        const node = event.target.closest?.("[data-key]");
        this._drag = {
          id: event.pointerId,
          x: event.clientX,
          y: event.clientY,
          moved: false,
          key: node ? node.getAttribute("data-key") : undefined,
        };
        view.setPointerCapture(event.pointerId);
      });
      view.addEventListener("pointermove", (event) => {
        const drag = this._drag;
        if (!drag || drag.id !== event.pointerId) {
          return;
        }
        const dx = event.clientX - drag.x;
        const dy = event.clientY - drag.y;
        if (!drag.moved && Math.hypot(dx, dy) < CLICK_SLOP) {
          return;
        }
        drag.moved = true;
        view.classList.add("panning");
        const scale = this._unitsPerPixel();
        this._view.x -= dx * scale;
        this._view.y -= dy * scale;
        drag.x = event.clientX;
        drag.y = event.clientY;
        this._userView = true;
        this._applyView();
      });
      const end = (event) => {
        const drag = this._drag;
        if (!drag || drag.id !== event.pointerId) {
          return;
        }
        this._drag = undefined;
        view.classList.remove("panning");
        if (!drag.moved && event.type === "pointerup") {
          this._select(drag.key === this._selected ? undefined : drag.key);
        }
      };
      view.addEventListener("pointerup", end);
      view.addEventListener("pointercancel", end);
      view.addEventListener(
        "wheel",
        (event) => {
          // Plain scrolling scrolls the dashboard; Ctrl (or a trackpad
          // pinch, which browsers report as Ctrl + scroll) zooms.
          if (!(event.ctrlKey || event.metaKey) || !this._view) {
            return;
          }
          event.preventDefault();
          this._zoom(event.deltaY < 0 ? 1 / ZOOM_STEP : ZOOM_STEP, this._pointAt(event));
        },
        { passive: false },
      );
      view.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && this._selected) {
          this._select(undefined);
        }
      });
    }

    /** View units per screen pixel (the SVG keeps its aspect ratio). */
    _unitsPerPixel() {
      const rect = this._svg.getBoundingClientRect();
      if (!rect.width || !rect.height) {
        return 1;
      }
      return Math.max(this._view.w / rect.width, this._view.h / rect.height);
    }

    _pointAt(event) {
      const rect = this._svg.getBoundingClientRect();
      const scale = this._unitsPerPixel();
      const marginX = (rect.width - this._view.w / scale) / 2;
      const marginY = (rect.height - this._view.h / scale) / 2;
      return {
        x: this._view.x + (event.clientX - rect.left - marginX) * scale,
        y: this._view.y + (event.clientY - rect.top - marginY) * scale,
      };
    }

    _zoom(factor, point = undefined) {
      const view = this._view;
      const fit = this._fitView;
      if (!view || !fit) {
        return;
      }
      // Between 8 times closer and 3 times further than the fitted view.
      const width = Math.min(fit.w * 3, Math.max(fit.w / 8, view.w * factor));
      const applied = width / view.w;
      const center = point ?? { x: view.x + view.w / 2, y: view.y + view.h / 2 };
      view.x = center.x - (center.x - view.x) * applied;
      view.y = center.y - (center.y - view.y) * applied;
      view.w *= applied;
      view.h *= applied;
      this._userView = true;
      this._applyView();
    }

    _fit() {
      this._userView = false;
      if (this._fitView) {
        this._view = { ...this._fitView };
        this._applyView();
      }
    }

    _applyView() {
      const { x, y, w, h } = this._view;
      this._svg.setAttribute(
        "viewBox",
        `${x.toFixed(1)} ${y.toFixed(1)} ${w.toFixed(1)} ${h.toFixed(1)}`,
      );
      // Keep nodes and text the same size on screen: scale them by the
      // view units per pixel.
      const scale = this._unitsPerPixel();
      this._svg.style.setProperty("--k", scale.toFixed(3));
      // Zoomed far out, the second label lines and signals would overlap.
      this._svg.classList.toggle("far", scale > 1.6);
      for (const glyph of this._svg.querySelectorAll(".glyph")) {
        glyph.setAttribute("transform", `scale(${scale.toFixed(3)})`);
      }
    }

    _select(key) {
      this._selected = key;
      this._highlight();
    }

    /** Mark the selected node, its links and its neighbours; dim the rest. */
    _highlight() {
      const drawn = this._drawn;
      if (!drawn) {
        return;
      }
      if (this._selected && !drawn.nodes.has(this._selected)) {
        this._selected = undefined;
      }
      const key = this._selected;
      const active = new Set(key ? [key] : []);
      for (const { link } of drawn.links) {
        if (link.from === key) {
          active.add(link.to);
        } else if (link.to === key) {
          active.add(link.from);
        }
      }
      this._svg.classList.toggle("has-selection", Boolean(key));
      for (const [nodeKey, { group }] of drawn.nodes) {
        group.classList.toggle("active", active.has(nodeKey));
        group.classList.toggle("selected", nodeKey === key);
      }
      for (const { link, line, label } of drawn.links) {
        const on = Boolean(key) && (link.from === key || link.to === key);
        line.classList.toggle("active", on);
        if (label) {
          label.classList.toggle("active", on);
        }
      }
      this._showDetails();
    }

    _showDetails() {
      const details = this._details;
      if (!details) {
        return;
      }
      details.textContent = "";
      const node = this._selected && this._drawn?.nodes.get(this._selected)?.node;
      if (!node) {
        html(
          "span",
          "hint",
          details,
          "Drag to pan, Ctrl + scroll to zoom. Click a device or proxy to highlight its connections.",
        );
        return;
      }
      const links = this._drawn.links.map(({ link }) => link);
      if (node.kind === "room") {
        const inside = links.filter((link) => link.to === node.key && link.device);
        html("div", "heading", details, `${node.room} · learned room`);
        html(
          "div",
          undefined,
          details,
          `No proxy of its own: ${inside.length} ${inside.length === 1 ? "device matches" : "devices match"} its learned signal pattern.`,
        );
      } else if (node.kind === "device") {
        const { device } = node;
        html("div", "heading", details, `${deviceName(device)} · ${deviceDetail(device)}`);
        html("div", undefined, details, device.why);
        const signals = device.links
          .map((link) => {
            const proxy = this._proxyName(link.proxy);
            return `${proxy} ${link.rssi} dBm${link.nearest ? " (nearest)" : ""}`;
          })
          .join(" · ");
        html("div", "muted", details, signals ? `Heard by: ${signals}` : "Not heard right now.");
      } else if (node.kind === "proxy") {
        const { proxy } = node;
        const heard = links.filter((link) => link.to === node.key && link.device);
        const counted = heard.filter((link) => link.kind === "nearest");
        html("div", "heading", details, `${proxy.name} · ${proxy.room ?? "no room"}`);
        html(
          "div",
          undefined,
          details,
          `Hears ${heard.length} ${heard.length === 1 ? "device" : "devices"}; ` +
            `nearest proxy for ${counted.length}.` +
            (proxy.room ? "" : " It has no room, so devices nearest to it are unassigned."),
        );
      } else {
        const proxies = links.filter((link) => link.kind === "hub").length;
        html("div", "heading", details, "Home Assistant");
        html("div", undefined, details, `${proxies} ${proxies === 1 ? "proxy" : "proxies"}.`);
      }
    }

    _proxyName(id) {
      const proxy = this._data?.proxies.find((item) => item.id === id);
      return proxy ? proxy.name : id;
    }

    // -- data to drawing ---------------------------------------------------------

    _render() {
      if (!this._svg) {
        return;
      }
      if (this._error) {
        this._svg.textContent = "";
        this._drawn = undefined;
        this._summary.textContent = "";
        this._message.textContent = this._error;
        this._showDetails();
        return;
      }
      const data = this._data;
      if (!data) {
        return;
      }
      this._message.textContent = "";
      const devices = data.devices.filter(
        (device) => this._config.showLeft || device.status !== "left",
      );
      const { nodes, links } = this._graph(data.proxies, devices, data.learned_rooms ?? []);
      this._place(nodes, links);
      this._draw(nodes, links);
      this._summarize(data, devices);
    }

    _summarize(data, devices) {
      const counts = {};
      for (const device of devices) {
        counts[device.status] = (counts[device.status] ?? 0) + 1;
      }
      const parts = Object.keys(STATUS)
        .filter((status) => counts[status])
        .map((status) => `${counts[status]} ${STATUS[status].label.toLowerCase()}`);
      if (devices.length === 0) {
        parts.push("No phone-like devices heard");
      }
      parts.push(`${data.proxies.length} ${data.proxies.length === 1 ? "proxy" : "proxies"}`);
      if (data.omitted) {
        parts.push(`${data.omitted} not shown`);
      }
      this._summary.textContent = parts.join(" · ");
    }

    _graph(proxies, devices, learnedRooms) {
      const nodes = [{ key: "hub", kind: "hub" }];
      const links = [];
      const proxyKeys = new Map();
      const roomProxies = new Map();
      proxies.forEach((proxy, index) => {
        const key = `p:${proxy.id}`;
        proxyKeys.set(proxy.id, key);
        nodes.push({ key, kind: "proxy", proxy, index, total: proxies.length });
        links.push({ from: "hub", to: key, kind: "hub", length: 280, strength: 0.2 });
        if (proxy.room) {
          const others = roomProxies.get(proxy.room) ?? [];
          // Proxies of one room stay close together.
          for (const other of others) {
            links.push({ from: other, to: key, kind: "room", length: 110, strength: 0.1 });
          }
          roomProxies.set(proxy.room, [...others, key]);
        }
      });
      // A learned room without a proxy gets a node of its own, which the
      // devices placed in it hang from.
      const roomKeys = new Map();
      const learned = new Set(learnedRooms);
      for (const device of devices) {
        const room = device.room;
        if (room && learned.has(room) && !roomProxies.has(room) && !roomKeys.has(room)) {
          const key = `r:${room}`;
          roomKeys.set(room, key);
          nodes.push({ key, kind: "room", room, index: roomKeys.size, total: proxies.length + 1 });
          links.push({ from: "hub", to: key, kind: "hub", length: 300, strength: 0.15 });
        }
      }
      for (const device of devices) {
        const key = `d:${device.key}`;
        const nearest = device.links.find((link) => link.nearest);
        const roomKey = device.room ? roomKeys.get(device.room) : undefined;
        nodes.push({
          key,
          kind: "device",
          device,
          anchor: roomKey ?? (nearest ? proxyKeys.get(nearest.proxy) : undefined),
        });
        if (roomKey) {
          links.push({ from: key, to: roomKey, kind: "learned", device, length: 70, strength: 0.08 });
        }
        // Not drawn: keeps the devices of a room together with its proxies.
        const inRoom = this._config.groupRooms && device.status !== "left" && roomProxies.get(device.room);
        for (const proxyKey of inRoom || []) {
          links.push({ from: key, to: proxyKey, kind: "cohesion", hidden: true, length: 75, strength: 0.04 });
        }
        for (const link of device.links) {
          const to = proxyKeys.get(link.proxy);
          if (!to) {
            continue;
          }
          const counts = link.nearest && !roomKey;
          links.push({
            from: key,
            to,
            kind: counts ? "nearest" : "hears",
            rssi: link.rssi,
            device,
            length: linkLength(link.rssi) + (counts ? 20 : 0),
            strength: counts ? 0.08 : 0.01,
          });
        }
      }
      return { nodes, links };
    }

    /** Place new nodes, then relax all of them with a small force model. */
    _place(nodes, links) {
      const positions = this._positions;
      const fresh = positions.size === 0;
      const keep = new Set(nodes.map((node) => node.key));
      for (const key of [...positions.keys()]) {
        if (!keep.has(key)) {
          positions.delete(key);
        }
      }
      positions.set("hub", { x: 0, y: 0 });
      for (const node of nodes) {
        if (positions.has(node.key)) {
          continue;
        }
        if (node.kind === "proxy" || node.kind === "room") {
          const turn = node.kind === "room" ? 0.5 + 0.37 * node.index : 0;
          const angle = (2 * Math.PI * (node.index + turn)) / Math.max(1, node.total);
          positions.set(node.key, { x: 280 * Math.cos(angle), y: 280 * Math.sin(angle) });
        } else {
          const anchor = positions.get(node.anchor) ?? { x: 0, y: 0 };
          const angle = 2 * Math.PI * unit(node.key);
          const out = Math.hypot(anchor.x, anchor.y) || 1;
          positions.set(node.key, {
            x: anchor.x + (anchor.x / out) * 60 + 50 * Math.cos(angle),
            y: anchor.y + (anchor.y / out) * 60 + 50 * Math.sin(angle),
          });
        }
      }

      let iterations = 30;
      if (fresh) {
        iterations = 400;
      } else if (this._hovering || this._drag) {
        iterations = 0;
      }
      const points = nodes.map((node) => positions.get(node.key));
      const charges = nodes.map((node) => CHARGE[node.kind]);
      const index = new Map(nodes.map((node, i) => [node.key, i]));
      for (let step = 0; step < iterations; step += 1) {
        const cooling = 1 - step / iterations;
        const forces = points.map(() => ({ x: 0, y: 0 }));
        for (let a = 0; a < points.length; a += 1) {
          for (let b = a + 1; b < points.length; b += 1) {
            let dx = points[a].x - points[b].x;
            let dy = points[a].y - points[b].y;
            let distance2 = dx * dx + dy * dy;
            if (distance2 < 1) {
              dx = unit(nodes[a].key + nodes[b].key) - 0.5;
              dy = unit(nodes[b].key + nodes[a].key) - 0.5;
              distance2 = dx * dx + dy * dy || 1;
            }
            const distance = Math.sqrt(distance2);
            const push = (2400 * charges[a] * charges[b]) / Math.max(distance2, 144);
            forces[a].x += (dx / distance) * push;
            forces[a].y += (dy / distance) * push;
            forces[b].x -= (dx / distance) * push;
            forces[b].y -= (dy / distance) * push;
          }
        }
        for (const link of links) {
          const a = index.get(link.from);
          const b = index.get(link.to);
          const dx = points[b].x - points[a].x;
          const dy = points[b].y - points[a].y;
          const distance = Math.hypot(dx, dy) || 1;
          const pull = (distance - link.length) * link.strength;
          forces[a].x += (dx / distance) * pull;
          forces[a].y += (dy / distance) * pull;
          forces[b].x -= (dx / distance) * pull;
          forces[b].y -= (dy / distance) * pull;
        }
        // Later refreshes only nudge (a few pixels at most), so the map does
        // not drift.
        const limit = fresh ? 0.5 + 19.5 * cooling : 0.05 + 0.25 * cooling;
        for (let i = 1; i < points.length; i += 1) {
          // Node 0 is Home Assistant: it stays in the middle.
          points[i].x += Math.max(-limit, Math.min(limit, forces[i].x * 0.5));
          points[i].y += Math.max(-limit, Math.min(limit, forces[i].y * 0.5));
        }
      }
    }

    _draw(nodes, links) {
      const root = this._svg;
      root.textContent = "";
      const positions = this._positions;
      let minX = Infinity;
      let minY = Infinity;
      let maxX = -Infinity;
      let maxY = -Infinity;
      for (const node of nodes) {
        const { x, y } = positions.get(node.key);
        minX = Math.min(minX, x);
        minY = Math.min(minY, y);
        maxX = Math.max(maxX, x);
        maxY = Math.max(maxY, y);
      }
      // Room for the labels, which sit to the right of each node.
      this._fitView = {
        x: minX - 40,
        y: minY - 40,
        w: Math.max(maxX - minX + 230, 300),
        h: Math.max(maxY - minY + 80, 200),
      };
      // Fit on the first drawing, and again only when a node would fall
      // outside the view, unless the user panned or zoomed.
      const view = this._view;
      const outside =
        !view ||
        minX < view.x + 10 ||
        minY < view.y + 10 ||
        maxX > view.x + view.w - 10 ||
        maxY > view.y + view.h - 10;
      if (!view || (!this._userView && outside && !this._hovering)) {
        this._view = { ...this._fitView };
      }
      this._applyView();

      const regionLayer = svg("g", {}, root);
      const linkLayer = svg("g", {}, root);
      const labelLayer = svg("g", {}, root);
      const nodeLayer = svg("g", {}, root);
      const drawn = { nodes: new Map(), links: [] };
      if (this._config.groupRooms) {
        this._drawRooms(nodes, regionLayer);
      }
      for (const link of links) {
        if (!link.hidden) {
          drawn.links.push(this._drawLink(link, linkLayer, labelLayer));
        }
      }
      for (const node of nodes) {
        const { x, y } = positions.get(node.key);
        const outer = svg("g", {
          class: "node",
          "data-key": node.key,
          transform: `translate(${x.toFixed(1)} ${y.toFixed(1)})`,
        }, nodeLayer);
        // Drawn at screen size: _applyView scales this group.
        const group = svg("g", { class: "glyph" }, outer);
        if (node.kind === "room") {
          svg("circle", { class: "halo", r: 16 }, group);
          svg("circle", {
            r: 11,
            fill: "none",
            stroke: ROOM_COLOR,
            "stroke-width": 2,
            "stroke-dasharray": "4 3",
          }, group);
          this._label(group, 18, node.room, "learned room", "proxy-label");
          svg("title", {}, group).textContent =
            `${node.room}\nLearned room: devices are placed here by their signal pattern.`;
        } else if (node.kind === "hub") {
          svg("rect", { class: "halo", x: -23, y: -23, width: 46, height: 46, rx: 11 }, group);
          svg("rect", { class: "hub", x: -18, y: -18, width: 36, height: 36, rx: 8 }, group);
          this._label(group, 26, "Home Assistant", undefined, "proxy-label");
        } else if (node.kind === "proxy") {
          const { proxy } = node;
          svg("circle", { class: "halo", r: 18 }, group);
          svg("circle", {
            class: "node-ring",
            r: 13,
            fill: proxy.room ? PROXY_COLOR : PROXY_NO_ROOM_COLOR,
          }, group);
          this._label(group, 20, proxy.name, proxy.room ?? "no room", "proxy-label");
          svg("title", {}, group).textContent =
            `${proxy.name}\n${proxy.room ? `Room: ${proxy.room}` : "No room: devices nearest to it are unassigned"}`;
        } else {
          this._drawDevice(node.device, group);
        }
        drawn.nodes.set(node.key, { node, group: outer });
      }
      this._drawn = drawn;
      this._applyView();
      this._highlight();
    }

    /**
     * Shade each room: a soft patch around each of its proxies and the
     * devices in it, in one tint per room. The proxy (or learned room) label
     * names it. Devices that have left are not part of a room any more.
     */
    _drawRooms(nodes, layer) {
      const members = new Map();
      for (const node of nodes) {
        let room;
        if (node.kind === "proxy") {
          room = node.proxy.room;
        } else if (node.kind === "room") {
          room = node.room;
        } else if (node.kind === "device" && node.device.status !== "left") {
          room = node.device.room;
        }
        if (!room) {
          continue;
        }
        const list = members.get(room) ?? [];
        list.push({ node, point: this._positions.get(node.key) });
        members.set(room, list);
      }
      const names = [...members.keys()].sort();
      for (const room of names) {
        const list = members.get(room);
        const color = ROOM_TINTS[names.indexOf(room) % ROOM_TINTS.length];
        const patch = svg("g", { class: "room-region", fill: color }, layer);
        for (const { node, point } of list) {
          svg("circle", {
            cx: point.x.toFixed(1),
            cy: point.y.toFixed(1),
            r: node.kind === "device" ? 44 : 58,
          }, patch);
        }
      }
    }

    _drawLink(link, linkLayer, labelLayer) {
      const a = this._positions.get(link.from);
      const b = this._positions.get(link.to);
      const line = svg("line", {
        x1: a.x.toFixed(1),
        y1: a.y.toFixed(1),
        x2: b.x.toFixed(1),
        y2: b.y.toFixed(1),
      }, linkLayer);
      if (link.kind === "hub") {
        line.setAttribute("class", "link hub-link");
        return { link, line };
      }
      // The signal is shown on the line a device counts for; on the other
      // lines only while the device or proxy is selected.
      const label = svg("text", {
        class: link.kind === "hears" ? "rssi extra" : "rssi",
        x: ((a.x + b.x) / 2).toFixed(1),
        y: ((a.y + b.y) / 2 - 3).toFixed(1),
        "text-anchor": "middle",
      }, labelLayer);
      label.textContent = String(link.rssi);
      if (link.kind === "hears") {
        line.setAttribute("class", "link hears");
        line.setAttribute("stroke-opacity", linkOpacity(link.rssi).toFixed(2));
        return { link, line, label };
      }
      const { device } = link;
      if (link.kind === "learned") {
        line.setAttribute("class", "link");
        line.setAttribute("stroke", STATUS[device.status]?.color ?? PROXY_NO_ROOM_COLOR);
        line.setAttribute("stroke-width", "2.5");
        line.setAttribute("stroke-dasharray", "2 3");
        label.remove();
        return { link, line };
      }
      if (link.kind === "room") {
        line.setAttribute("class", "link");
        line.setAttribute("stroke", ROOM_COLOR);
        line.setAttribute("stroke-opacity", "0.25");
        label.remove();
        return { link, line };
      }
      line.setAttribute("class", "link");
      line.setAttribute("stroke", STATUS[device.status]?.color ?? PROXY_NO_ROOM_COLOR);
      line.setAttribute("stroke-width", "2.5");
      line.setAttribute("stroke-opacity", device.status === "left" ? "0.4" : "0.85");
      if (!device.room) {
        line.setAttribute("stroke-dasharray", "6 4");
      }
      return { link, line, label };
    }

    _drawDevice(device, group) {
      const status = STATUS[device.status] ?? STATUS.left;
      const name = deviceName(device);
      const detail = deviceDetail(device);
      const counted = device.status === "visitor" || device.status === "household";
      svg("circle", { class: "halo", r: 14 }, group);
      if (counted && !device.room) {
        svg("circle", {
          r: 11,
          fill: "none",
          stroke: status.color,
          "stroke-width": 1.5,
          "stroke-dasharray": "3 2",
        }, group);
      }
      svg("circle", {
        class: "node-ring",
        r: 8,
        fill: status.color,
        opacity: device.status === "left" ? 0.6 : 1,
      }, group);
      this._label(group, 14, name, detail, "label");
      const signals = device.links
        .map(
          (link) =>
            `${this._proxyName(link.proxy)}: ${link.rssi} dBm${link.nearest ? " (nearest)" : ""}`,
        )
        .join("\n");
      const visits = device.identity && device.visits > 1 ? `\nVisit ${device.visits}` : "";
      svg("title", {}, group).textContent =
        `${name} · ${detail}${visits}\n${device.why}${signals ? `\n\n${signals}` : ""}`;
    }

    _label(group, dx, text, sub, className) {
      const label = svg("text", { class: className, x: dx, y: sub ? -1 : 4 }, group);
      label.textContent = text;
      if (sub) {
        const second = svg("text", { class: "sub", x: dx, y: 12 }, group);
        second.textContent = sub;
      }
    }
  }

  customElements.define(TAG, AnonPresenceMapCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: TAG,
    name: "Anonymous BLE Presence map",
    description:
      "Bluetooth proxies and the phone-like devices they hear, without addresses.",
    preview: false,
    documentationURL: "https://github.com/Kokbo/ha-anon-presence#proxy-map",
  });
})();
