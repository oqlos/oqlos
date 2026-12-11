import { useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { canConnectRoleAccessPath, normalizeConnectRole } from "../utils/rbac.policy.js";
import { useAppConfig } from "../context/AppConfigProvider";
import { useI18n } from "../i18n/I18nProvider";
import { preserveUiNavSearchParams } from "../utils/ui-url-args-cookie.js";
import { MENU_CONFIG, readMenuPrefs, resolveMenuItems, serializeMenuConfig, writeMenuPrefs } from "../config/menu.config.js";
import { MenuIcon } from "../config/menu.icons.jsx";
import { HardwareApi } from "../api/hardwareApi.js";

export default function SharedNav({
  navContext = null,
  viewTabs = null,
  viewMode = null,
  onViewModeChange = null,
  viewModeAriaLabel = "",
}) {
  const location = useLocation();
  const config = useAppConfig();
  const { role, patch, iframeChild, isAdmin } = config;
  const { t } = useI18n();
  const currentPath = location.pathname;
  const roleKey = normalizeConnectRole(role);
  const hasViewTabs = Array.isArray(viewTabs) && viewTabs.length > 0 && typeof onViewModeChange === "function";
  const hostLabel = typeof window !== "undefined" ? window.location.host : "OqlOS";

  const [orientation, setOrientation] = useState(() => readMenuPrefs().orientation || MENU_CONFIG.orientation);
  const [labels, setLabels] = useState(() => {
    const prefs = readMenuPrefs();
    return typeof prefs.labels === "boolean" ? prefs.labels : MENU_CONFIG.labels;
  });
  const [menuConfig, setMenuConfig] = useState(MENU_CONFIG);
  const [menuSaveState, setMenuSaveState] = useState("");
  const longPressTimer = useRef(null);
  const longPressTriggered = useRef(false);

  useEffect(() => {
    writeMenuPrefs({ orientation, labels });
  }, [orientation, labels]);
  useEffect(() => {
    let active = true;
    HardwareApi.getUiMenu()
      .then((payload) => {
        const menu = payload?.menu;
        if (active && menu && Array.isArray(menu.items) && menu.items.length > 0) {
          setMenuConfig((current) => ({ ...current, ...menu }));
        }
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);
  useEffect(() => () => {
    if (longPressTimer.current) clearTimeout(longPressTimer.current);
  }, []);

  const menuItems = resolveMenuItems(menuConfig, roleKey, config.user).filter((item) =>
    canConnectRoleAccessPath(item.path || item.href, roleKey),
  );
  const menuGroups = [];
  for (const item of menuItems) {
    const group = item.group || "general";
    let bucket = menuGroups.find((entry) => entry.id === group);
    if (!bucket) {
      bucket = { id: group, items: [] };
      menuGroups.push(bucket);
    }
    bucket.items.push(item);
  }
  const hasMenuGroups = menuGroups.length > 0;
  const groupLabel = (group) => t(`nav.group.${group}`, (menuConfig.groupLabels || MENU_CONFIG.groupLabels)[group] || group);
  const toggleConfig = menuConfig.toggle || MENU_CONFIG.toggle;

  const clearMenuLongPress = () => {
    if (longPressTimer.current) {
      clearTimeout(longPressTimer.current);
      longPressTimer.current = null;
    }
  };
  const handleMenuTogglePointerDown = (event) => {
    if (event.button !== undefined && event.button !== 0) return;
    longPressTriggered.current = false;
    clearMenuLongPress();
    longPressTimer.current = setTimeout(() => {
      longPressTriggered.current = true;
      setLabels((value) => !value);
    }, toggleConfig.longPressMs);
  };
  const handleMenuToggleClick = () => {
    if (longPressTriggered.current) {
      longPressTriggered.current = false;
      return;
    }
    setOrientation((value) => (value === "horizontal" ? "vertical" : "horizontal"));
  };
  const menuToggleTitle = t("topbar.menu-toggle", "Klik: poziomo/pionowo · przytrzymaj: etykiety");

  const saveMenu = async () => {
    setMenuSaveState(t("topbar.menu-saving", "Zapisuję…"));
    try {
      const document = JSON.parse(serializeMenuConfig(menuConfig, { orientation, labels }));
      await HardwareApi.saveUiMenu(document, config.role);
      setMenuSaveState(t("topbar.menu-saved", "Zapisano"));
    } catch {
      setMenuSaveState(t("topbar.menu-save-failed", "Błąd zapisu"));
    }
  };

  const renderNavItem = (item) => {
    const itemPath = item.path || item.href;
    const active = item.path ? currentPath === item.path || currentPath.startsWith(`${item.path}/`) : false;
    const className = `nav-link nav-route-link ${active ? "active" : ""}`;
    const label = t(item.labelKey);
    const content = (
      <>
        <MenuIcon name={item.icon} className="nav-link-icon" />
        <span className="nav-link-label">{label}</span>
      </>
    );
    if (item.href) {
      return (
        <a
          key={item.href}
          href={item.href}
          className={className}
          title={labels ? undefined : label}
          aria-label={label}
        >
          {content}
        </a>
      );
    }
    return (
      <Link
        key={itemPath}
        to={preserveUiNavSearchParams(item.path, location.search)}
        className={className}
        title={labels ? undefined : label}
        aria-label={label}
      >
        {content}
      </Link>
    );
  };

  const renderMenuGroups = () => menuGroups.map((group) => (
    <div key={group.id} className="nav-menu-group" role="group" aria-label={groupLabel(group.id)}>
      <span className="nav-menu-group-label" aria-hidden="true">{groupLabel(group.id)}</span>
      {group.items.map(renderNavItem)}
    </div>
  ));

  return (
    <nav className="nav">
      <div className="nav-top">
        <div className="nav-top-start">
          <div className="nav-brand">
            <Link to={preserveUiNavSearchParams("/status", location.search)} className="nav-brand-title">OqlOS</Link>
            <span className="nav-brand-host">{hostLabel}</span>
          </div>
          {navContext ? <div className="nav-context">{navContext}</div> : null}
        </div>
        {!iframeChild && (
          <div className="nav-controls">
            <label className="nav-control-label" htmlFor="nav-input-mode-select">
            <select
              id="nav-input-mode-select"
              className="nav-control-select"
              value={config.mode || "keyboard"}
              onChange={(e) => patch({ mode: e.target.value })}
              title={t("topbar.input-mode.title", "Tryb sterowania")}
            >
              <option value="keyboard">KEYBOARD</option>
              <option value="encoder">ENCODER</option>
              <option value="scanner">SCANNER</option>
            </select>
          </label>

          <div className="connect-font-control">
            <button
              type="button"
              data-size="default"
              className={`cf-btn cf-md role-force ${config.font === "default" ? "active" : ""}`}
              onClick={() => patch({ font: "default" })}
              title={t("font.size.default", "Domyślna czcionka")}
            >
              A
            </button>
            <button
              type="button"
              data-size="large"
              className={`cf-btn cf-lg role-force ${config.font === "large" ? "active" : ""}`}
              onClick={() => patch({ font: "large" })}
              title={t("font.size.large", "Duża czcionka")}
            >
              A+
            </button>
            <button
              type="button"
              data-size="xlarge"
              className={`cf-btn cf-xl role-force ${config.font === "xlarge" ? "active" : ""}`}
              onClick={() => patch({ font: "xlarge" })}
              title={t("font.size.xlarge", "Bardzo duża czcionka")}
            >
              A++
            </button>
          </div>

          <select
            className="nav-control-select theme-select"
            value={config.theme}
            onChange={(e) => patch({ theme: e.target.value })}
            title={t("topbar.theme-title", "Motyw UI")}
          >
            <option value="dark">Dark</option>
            <option value="light">Light</option>
            <option value="high-contrast">High Contrast</option>
          </select>

          <select
            className="nav-control-select lang-select"
            value={config.lang}
            onChange={(e) => patch({ lang: e.target.value })}
            title={t("topbar.lang-title", "Język")}
          >
            <option value="pl">PL</option>
            <option value="en">EN</option>
            <option value="de">DE</option>
            <option value="ru">RU</option>
            <option value="ua">UA</option>
            <option value="cs">CS</option>
          </select>

          <button
            type="button"
            className="nav-control-btn size-toggle-btn role-force"
            onClick={() => {
              const params = new URLSearchParams(window.location.search);
              const rawSize = params.get("size");
              const nextSize = rawSize === "100" ? 1280 : 100;
              patch({ size: nextSize });
            }}
            title={t("topbar.toggle-view", "Zmień rozmiar widoku")}
          >
            {new URLSearchParams(window.location.search).get("size") === "100" ? "1280×800" : "100%"}
          </button>
          </div>
        )}
      </div>
      <div className={`nav-menu nav-menu--${orientation} ${labels ? "nav-menu--labels" : "nav-menu--icons-only"}`}>
        <button
          id="sidebar-toggle-btn"
          type="button"
          className={`nav-control-btn sidebar-toggle-btn nav-menu-toggle role-force ${orientation === "vertical" ? "active" : ""}`}
          onClick={handleMenuToggleClick}
          onPointerDown={handleMenuTogglePointerDown}
          onPointerUp={clearMenuLongPress}
          onPointerLeave={clearMenuLongPress}
          onPointerCancel={clearMenuLongPress}
          onContextMenu={(event) => event.preventDefault()}
          title={menuToggleTitle}
          aria-label={menuToggleTitle}
          aria-pressed={orientation === "vertical"}
        >
          <MenuIcon name={toggleConfig.icon} className="nav-menu-toggle-icon" />
        </button>
        {hasMenuGroups ? renderMenuGroups() : null}
        {isAdmin && hasMenuGroups ? (
          <button
            type="button"
            className="nav-control-btn nav-menu-save role-force"
            onClick={saveMenu}
            title={menuSaveState || t("topbar.menu-save", "Zapisz menu jako konfigurację OQL")}
            aria-label={t("topbar.menu-save", "Zapisz menu jako konfigurację OQL")}
          >
            <MenuIcon name="save" className="nav-menu-save-icon" />
          </button>
        ) : null}
        {hasViewTabs ? (
          <>
            {hasMenuGroups ? <span className="nav-menu-divider" aria-hidden="true" /> : null}
            <div
              className="nav-view-toggle"
              role="tablist"
              aria-label={viewModeAriaLabel}
            >
              {viewTabs.map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={viewMode === tab.id}
                  className={`nav-view-tab role-force ${viewMode === tab.id ? "active" : ""}`}
                  onClick={() => onViewModeChange(tab.id)}
                >
                  {tab.label}
                </button>
              ))}
            </div>
          </>
        ) : null}
      </div>
    </nav>
  );
}
