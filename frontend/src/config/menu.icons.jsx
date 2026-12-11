/**
 * SVG icon registry for the navigation menu.
 *
 * Every icon uses a 24x24 viewBox, `currentColor` and no hard-coded colours so
 * themes and CSS variables control the colour. Emoji are not permitted in menu
 * data or chrome (wellmanifest/menu MENU-002).
 */
export const MENU_ICONS = {
  status: ["M4 19V5M4 19H20M7 16l4-5 3 3 5-7"],
  modbus: ["M9 3v6M15 3v6M7 9h10v3a5 5 0 0 1-10 0V9ZM12 17v4"],
  coils: ["M3 12h3l2-5 3 10 3-10 2 5h5"],
  "m5-out": ["M7 7h10v10H7zM9 9h6v6H9zM3 9h4M3 15h4M17 9h4M17 15h4"],
  rtc: ["M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16ZM12 8v4l3 2"],
  motor: ["M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8ZM12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9 7 7M17 17l2.1 2.1M4.9 19.1 7 17M17 7l2.1-2.1"],
  scenarios: ["M3 7a2 2 0 0 1 2-2h4l2 2h6a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z"],
  panel: ["M3 4h18v12H3zM8 20h8M12 16v4"],
  "api-docs": ["M5 3h14v18H7a2 2 0 0 1-2-2V3ZM9 3v18M12 8h4M12 12h4"],
  menu: ["M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"],
  save: ["M5 3h11l3 3v15H5V3Zm3 0v5h8V3M8 13h8v6H8z"],
};

export function MenuIcon({ name, className = "", ...rest }) {
  const paths = MENU_ICONS[name];
  if (!paths) return null;
  return (
    <span className={`icon svg ${className}`.trim()} data-icon={name} aria-hidden="true" {...rest}>
      <svg
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        focusable="false"
        aria-hidden="true"
      >
        {paths.map((d) => (
          <path key={d} d={d} />
        ))}
      </svg>
    </span>
  );
}
