// components/Sidebar.tsx — global left nav (UX.md §1: persistent sidebar,
// Proxies / Channels / Settings, visible on S1-S3). Tokens only (DESIGN.md).

import { NavLink } from "react-router-dom";

interface NavItem {
  to: string;
  label: string;
  /** Exact-match route (only "/" needs this — NavLink otherwise treats a
   * parent path as active for any nested child route). */
  end?: boolean;
}

const NAV_ITEMS: readonly NavItem[] = [
  { to: "/", label: "Proxies", end: true },
  { to: "/channels", label: "Channels" },
  { to: "/settings", label: "Settings" },
];

export default function Sidebar() {
  return (
    <nav
      aria-label="Primary"
      className="flex h-screen w-sidebar shrink-0 flex-col gap-1 border-r border-border bg-surface-raised p-3"
    >
      <span className="px-2 py-2 text-label text-muted-foreground">Proxy Pool</span>
      <ul className="flex flex-col gap-1">
        {NAV_ITEMS.map((item) => (
          <li key={item.to}>
            <NavLink
              to={item.to}
              end={item.end}
              className={({ isActive }) =>
                [
                  "flex h-touch items-center rounded-md px-3 text-label transition-colors duration-fast",
                  isActive
                    ? "bg-accent-muted text-accent"
                    : "text-muted-foreground hover:bg-surface-overlay hover:text-foreground",
                ].join(" ")
              }
            >
              {item.label}
            </NavLink>
          </li>
        ))}
      </ul>
    </nav>
  );
}
