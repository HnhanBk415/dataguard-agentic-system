import type { CSSProperties } from "react";
import alert from "../assets/icons/alert.svg";
import book from "../assets/icons/book.svg";
import check from "../assets/icons/check.svg";
import chevronDown from "../assets/icons/chevron-down.svg";
import clock from "../assets/icons/clock.svg";
import database from "../assets/icons/database.svg";
import download from "../assets/icons/download.svg";
import fileText from "../assets/icons/file-text.svg";
import home from "../assets/icons/home.svg";
import inbox from "../assets/icons/inbox.svg";
import info from "../assets/icons/info.svg";
import link from "../assets/icons/link.svg";
import list from "../assets/icons/list.svg";
import logOut from "../assets/icons/log-out.svg";
import play from "../assets/icons/play.svg";
import shieldCheck from "../assets/icons/shield-check.svg";
import upload from "../assets/icons/upload.svg";
import user from "../assets/icons/user.svg";
import x from "../assets/icons/x.svg";

/** 16px stroke icons exported from Figma (Components › Icons, node 4:2). */
const ICONS = {
  alert,
  book,
  check,
  "chevron-down": chevronDown,
  clock,
  database,
  download,
  "file-text": fileText,
  home,
  inbox,
  info,
  link,
  list,
  "log-out": logOut,
  play,
  "shield-check": shieldCheck,
  upload,
  user,
  x,
} as const;

export type IconName = keyof typeof ICONS;

/** Renders the SVG asset as a CSS mask so the stroke follows `currentColor`. */
export function Icon({ name, size = 16, className = "" }: { name: IconName; size?: number; className?: string }) {
  const style = { width: size, height: size, "--icon-src": `url("${ICONS[name]}")` } as CSSProperties;
  return <span className={`icon ${className}`} style={style} aria-hidden="true" />;
}
