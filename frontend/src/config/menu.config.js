/**
 * Declarative navigation menu configuration.
 *
 * `items[].roles` is the menu visibility contract; the route guard in
 * `rbac.policy.js` remains the access fallback. `roleOverrides`/`userOverrides`
 * allow per-role and per-user ordering/hiding without touching the component.
 * The configuration is serializable to the OqlOS `ui.menu` configuration
 * document (`serializeMenuConfig`) so the current state can be stored as
 * deployment configuration.
 */
export const MENU_PREFS_KEY = "oqlos.menu.prefs";

const OPERATORS = ["admin", "manager", "technician", "operator", "viewer"];

export const MENU_CONFIG = {
  orientation: "horizontal",
  labels: true,
  toggle: { icon: "menu", shortClick: "orientation", longPressMs: 550, longPress: "labels" },
  groupLabels: {
    hardware: "Hardware",
    motion: "Motion",
    scenarios: "Scenarios",
    diagnostics: "Diagnostics",
  },
  items: [
    { id: "status", path: "/status", labelKey: "nav.hardware", icon: "status", order: 10, group: "hardware", roles: OPERATORS },
    { id: "hardware-modbus", path: "/hardware-modbus", labelKey: "nav.modbus", icon: "modbus", order: 20, group: "hardware", roles: OPERATORS },
    { id: "hardware-coils", path: "/hardware-coils", labelKey: "nav.coilTest", icon: "coils", order: 30, group: "hardware", roles: OPERATORS },
    { id: "hardware-m5-out", path: "/hardware-m5-out", labelKey: "nav.m5Out", icon: "m5-out", order: 40, group: "hardware", roles: OPERATORS },
    { id: "hardware-rtc", path: "/hardware-rtc", labelKey: "nav.rtc", icon: "rtc", order: 50, group: "hardware", roles: OPERATORS },
    { id: "motor-services", path: "/motor-services", labelKey: "nav.motorServices", icon: "motor", order: 60, group: "motion", roles: OPERATORS },
    { id: "scenario-files", path: "/scenario-files", labelKey: "nav.scenarioFiles", icon: "scenarios", order: 70, group: "scenarios", roles: OPERATORS },
    { id: "panel", path: "/panel", labelKey: "nav.panel", icon: "panel", order: 80, group: "diagnostics", roles: OPERATORS },
    { id: "api-docs", path: "/api-docs", labelKey: "nav.apiDocs", icon: "api-docs", order: 90, group: "diagnostics", roles: OPERATORS },
  ],
  roleOverrides: {
    system: {},
    admin: {},
    manager: {},
    technician: {},
    operator: { hide: ["api-docs"] },
    viewer: { hide: ["api-docs"] },
    guest: {
      hide: [
        "hardware-modbus",
        "hardware-coils",
        "hardware-m5-out",
        "hardware-rtc",
        "motor-services",
        "scenario-files",
        "panel",
        "api-docs",
      ],
      order: ["status"],
    },
  },
  userOverrides: {},
};

export function readMenuPrefs() {
  if (typeof window === "undefined") return {};
  try {
    return JSON.parse(window.localStorage.getItem(MENU_PREFS_KEY) || "{}") || {};
  } catch {
    return {};
  }
}

export function writeMenuPrefs(prefs) {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(MENU_PREFS_KEY, JSON.stringify(prefs));
  } catch {
    // localStorage can be unavailable in hardened/private contexts.
  }
}

export function resolveMenuItems(config, role, user) {
  const resolved = config || MENU_CONFIG;
  const roleKey = String(role || "operator");
  const roleOverride = (resolved.roleOverrides || {})[roleKey] || {};
  const userOverride = (user && (resolved.userOverrides || {})[user]) || {};
  const hidden = new Set([...(roleOverride.hide || []), ...(userOverride.hide || [])]);
  const items = (resolved.items || []).filter(
    (item) => !hidden.has(item.id) && (roleKey === "system" || (item.roles || []).includes(roleKey)),
  );
  const order = userOverride.order || roleOverride.order || null;
  if (order) {
    const rank = new Map(order.map((id, index) => [id, index]));
    items.sort(
      (left, right) =>
        (rank.get(left.id) ?? Number.MAX_SAFE_INTEGER) - (rank.get(right.id) ?? Number.MAX_SAFE_INTEGER),
    );
  } else {
    items.sort((left, right) => left.order - right.order);
  }
  return items;
}

/** Serializable current menu configuration for the OqlOS `ui.menu` document. */
export function serializeMenuConfig(config = MENU_CONFIG, { orientation = config.orientation, labels = config.labels } = {}) {
  const resolved = config || MENU_CONFIG;
  return JSON.stringify(
    {
      schema: "wellmanifest.menu/v1",
      orientation,
      labels,
      toggle: resolved.toggle || MENU_CONFIG.toggle,
      groupLabels: resolved.groupLabels || {},
      items: resolved.items || [],
      roleOverrides: resolved.roleOverrides || {},
      userOverrides: resolved.userOverrides || {},
    },
    null,
    2,
  ) + "\n";
}
