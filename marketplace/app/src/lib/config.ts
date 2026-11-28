import Constants from "expo-constants";

/** The lister queue (Cloudflare Worker). Set in app.json -> expo.extra.apiBase. */
export const API_BASE: string =
  (Constants.expoConfig?.extra?.apiBase as string | undefined)?.replace(/\/+$/, "") ??
  "https://zent-marketplace.addis-herald-web.workers.dev";

export const APP_VERSION: string = Constants.expoConfig?.version ?? "dev";
