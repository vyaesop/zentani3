// The fill recipe: how the phone finds fields on Facebook's create-listing
// form. It is data (label patterns and option choices), never code, so it can
// be fixed here when Facebook renames a field, without a new app build.
// Patterns are JavaScript RegExp sources, matched case-insensitively.

export interface FieldRule {
  /** Patterns matched against a field's label. */
  labels: string[];
}
export interface ChoiceRule extends FieldRule {
  /** Option patterns in order of preference; the first that matches wins. */
  want: string[];
  /** Text typed when the field is a type-to-search box. */
  search: string;
}
export interface Recipe {
  version: number;
  /** Facebook's desktop site: the only form that takes birr, all photos and plain labels (phase 0, 2026-11-28). */
  createUrl: string;
  sellingUrl: string;
  fields: {
    title: FieldRule;
    price: FieldRule & { currencyOk: string[]; currencyBad: string[] };
    description: FieldRule;
    category: ChoiceRule;
    condition: ChoiceRule;
    size: FieldRule;
    color: FieldRule;
    brand: FieldRule;
    sku: FieldRule;
    location: FieldRule;
    aiLabel: FieldRule;
  };
  /** Per zentanee category (lower-case title): category option patterns to use instead. */
  categoryOverrides: Record<string, string[]>;
  /** Text patterns that mean "you just published" on the page after Publish. */
  publishedUrlPatterns: string[];
}

export const DEFAULT_RECIPE: Recipe = {
  version: 1,
  createUrl: "https://www.facebook.com/marketplace/create/item",
  sellingUrl: "https://www.facebook.com/marketplace/you/selling",
  fields: {
    title: { labels: ["^title\\b", "\\btitle\\b", "what are you selling", "ርዕስ"] },
    price: {
      labels: ["^price\\b", "\\bprice\\b", "ዋጋ"],
      currencyOk: ["^br", "\\bbr\\b", "etb", "birr", "ብር"],
      currencyBad: ["\\$", "usd", "us dollar"],
    },
    description: { labels: ["^description\\b", "\\bdescription\\b", "መግለጫ"] },
    category: {
      labels: ["^category\\b", "ምድብ"],
      want: ["women'?s clothing", "clothing\\s*(&|and)\\s*(shoes|accessories)", "^apparel", "clothing"],
      search: "Clothing",
    },
    condition: {
      labels: ["^condition\\b", "ሁኔታ"],
      want: ["^new$", "^new\\b", "brand new"],
      search: "New",
    },
    size: { labels: ["^size\\b"] },
    color: { labels: ["^colou?r\\b"] },
    brand: { labels: ["^brand\\b"] },
    sku: { labels: ["^sku\\b"] },
    location: { labels: ["^location\\b", "አካባቢ"] },
    aiLabel: { labels: ["^add ai label"] },
  },
  categoryOverrides: {},
  publishedUrlPatterns: ["/marketplace/you/selling", "/marketplace/item/\\d+"],
};

/** Accepts a stored recipe only if it parses and every pattern compiles. */
export function parseRecipe(json: string | null | undefined): Recipe | null {
  if (!json) return null;
  try {
    const recipe = JSON.parse(json) as Recipe;
    if (typeof recipe.version !== "number" || !recipe.fields || typeof recipe.createUrl !== "string") return null;
    const sources: string[] = [];
    for (const rule of Object.values(recipe.fields) as Array<Partial<ChoiceRule> & { currencyOk?: string[]; currencyBad?: string[] }>) {
      sources.push(...(rule.labels ?? []), ...(rule.want ?? []), ...(rule.currencyOk ?? []), ...(rule.currencyBad ?? []));
    }
    for (const list of Object.values(recipe.categoryOverrides ?? {})) sources.push(...list);
    sources.push(...(recipe.publishedUrlPatterns ?? []));
    for (const source of sources) new RegExp(source, "i");
    return recipe;
  } catch {
    return null;
  }
}
