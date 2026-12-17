import { useEffect, useState, type AnchorHTMLAttributes, type MouseEvent } from "react";

/** Minimal hash router: no extra dependency, works with static hosting. */
export interface Location {
  route: string;
  path: string;
  query: URLSearchParams;
}

function read(): Location {
  const raw = window.location.hash.replace(/^#/, "") || "/";
  const startOfQuery = raw.indexOf("?");
  const path = startOfQuery < 0 ? raw : raw.slice(0, startOfQuery);
  const search = startOfQuery < 0 ? "" : raw.slice(startOfQuery + 1);
  return { route: raw, path: path || "/", query: new URLSearchParams(search) };
}

export function navigate(to: string, replace = false) {
  const target = `#${to}`;
  if (replace) {
    window.location.replace(target);
  } else {
    window.location.hash = to;
  }
}

export function useLocation(): Location {
  const [loc, setLoc] = useState(read);
  useEffect(() => {
    const onChange = () => setLoc(read());
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return loc;
}

/** Match "/runs/:id" style patterns; returns params or null. */
export function match(pattern: string, path: string): Record<string, string> | null {
  const p = pattern.split("/").filter(Boolean);
  const s = path.split("/").filter(Boolean);
  if (p.length !== s.length) return null;
  const params: Record<string, string> = {};
  for (let i = 0; i < p.length; i += 1) {
    if (p[i].startsWith(":")) {
      params[p[i].slice(1)] = decodeURIComponent(s[i]);
    } else if (p[i] !== s[i]) {
      return null;
    }
  }
  return params;
}

export function Link({
  to,
  onClick,
  ...rest
}: AnchorHTMLAttributes<HTMLAnchorElement> & { to: string }) {
  return (
    <a
      href={`#${to}`}
      onClick={(e: MouseEvent<HTMLAnchorElement>) => {
        onClick?.(e);
      }}
      {...rest}
    />
  );
}
