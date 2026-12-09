// Shared code of the card and the panel. Defines no custom element (plan v0.3, section 2).

// The served path is /ev_charge_monitor/<version>/shared.js: the folder name is the version.
export function versionFromUrl(url) {
  const parts = new URL(url).pathname.split("/");
  return parts.at(-2) ?? "";
}

export const VERSION = versionFromUrl(import.meta.url);
