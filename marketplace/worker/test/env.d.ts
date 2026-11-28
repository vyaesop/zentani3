import type { D1Migration } from "@cloudflare/vitest-plugin";

declare global {
  namespace Cloudflare {
    interface Env {
      TEST_MIGRATIONS: D1Migration[];
      WEBHOOK_SECRET: string;
      TELEGRAM_BOT_TOKEN?: string;
      TELEGRAM_ALERT_CHAT_ID?: string;
    }
  }
}
