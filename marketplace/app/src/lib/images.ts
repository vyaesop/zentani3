export interface ImagePayload {
  name: string;
  mime: string;
  b64: string;
}

async function toBase64(url: string): Promise<{ b64: string; mime: string }> {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`photo download failed (${res.status})`);
  const blob = await res.blob();
  const b64 = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1] ?? "");
    reader.onerror = () => reject(new Error("photo read failed"));
    reader.readAsDataURL(blob);
  });
  return { b64, mime: blob.type && blob.type.startsWith("image/") ? blob.type : "image/jpeg" };
}

/** Downloads the listing photos for injection into Facebook's upload box. */
export async function downloadImages(sku: string, urls: string[], onProgress?: (done: number) => void): Promise<ImagePayload[]> {
  let done = 0;
  return Promise.all(
    urls.map(async (url, index) => {
      const { b64, mime } = await toBase64(url);
      onProgress?.(++done);
      return { name: `zentanee-${sku}-${index + 1}.jpg`, mime, b64 };
    }),
  );
}
