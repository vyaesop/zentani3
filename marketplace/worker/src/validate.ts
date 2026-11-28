import type { ListingData } from "./types";

export class BadRequest extends Error {}

const str = (value: unknown, field: string, max: number, required = false): string => {
  if (value === undefined || value === null) {
    if (required) throw new BadRequest(`${field} is required`);
    return "";
  }
  if (typeof value !== "string") throw new BadRequest(`${field} must be a string`);
  const trimmed = value.trim();
  if (required && !trimmed) throw new BadRequest(`${field} is required`);
  return trimmed.slice(0, max);
};

/** Validates and normalises a product sent by Django. Throws BadRequest. */
export function parseListingData(input: unknown): ListingData {
  if (!input || typeof input !== "object") throw new BadRequest("product must be an object");
  const raw = input as Record<string, unknown>;

  const id = raw.id;
  if (typeof id !== "number" || !Number.isInteger(id) || id <= 0) throw new BadRequest("product.id must be a positive integer");

  const price = raw.price;
  if (typeof price !== "number" || !Number.isFinite(price) || price <= 0) throw new BadRequest("product.price must be positive");

  const images = Array.isArray(raw.images) ? raw.images : [];
  const cleanImages = images
    .filter((u): u is string => typeof u === "string" && /^https:\/\//.test(u))
    .slice(0, 10);
  if (!cleanImages.length) throw new BadRequest("product.images needs at least one https URL");

  const sizes = Array.isArray(raw.sizes) ? raw.sizes : [];

  return {
    id,
    sku: str(raw.sku, "product.sku", 64, true),
    title: str(raw.title, "product.title", 150, true),
    price: Math.round(price),
    description: str(raw.description, "product.description", 5000),
    images: cleanImages,
    sizes: sizes.filter((s): s is string => typeof s === "string" && !!s.trim()).map((s) => s.trim().slice(0, 20)).slice(0, 20),
    color: str(raw.color, "product.color", 80),
    material: str(raw.material, "product.material", 120),
    brand: str(raw.brand, "product.brand", 80),
    category: str(raw.category, "product.category", 80),
    url: str(raw.url, "product.url", 300),
    source: raw.source === "supplier" ? "supplier" : "site",
  };
}
