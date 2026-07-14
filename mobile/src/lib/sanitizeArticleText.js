const ENTITY_PATTERN = /&(?:#\d+|#x[\da-f]+|[a-z][\da-z]+);/i;
const TAG_PATTERN = /<\/?[a-z][\s\S]*>/i;
const DANGEROUS_BLOCK_PATTERN = /<(script|style|iframe|object|embed|noscript|template|svg|math)\b[\s\S]*?<\/\1>/gi;

function decodeEntities(value) {
  let text = String(value || "");
  if (!ENTITY_PATTERN.test(text) || typeof document === "undefined") return text;

  const textarea = document.createElement("textarea");
  for (let i = 0; i < 3 && ENTITY_PATTERN.test(text); i += 1) {
    textarea.innerHTML = text;
    const decoded = textarea.value;
    if (decoded === text) break;
    text = decoded;
  }
  return text;
}

function stripTags(value) {
  const text = String(value || "").replace(DANGEROUS_BLOCK_PATTERN, " ");
  if (!TAG_PATTERN.test(text)) return text;

  if (typeof DOMParser === "undefined") {
    return text.replace(/<[^>]+>/g, " ");
  }

  const doc = new DOMParser().parseFromString(text, "text/html");
  doc.querySelectorAll("script,style,iframe,object,embed,noscript,template,svg,math").forEach((node) => {
    node.remove();
  });
  return doc.body?.textContent || "";
}

export function sanitizeArticleText(value, { maxLength = 0 } = {}) {
  let text = decodeEntities(value);
  text = stripTags(text);
  text = decodeEntities(text);
  text = text
    .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, "")
    .replace(/\s+/g, " ")
    .trim();

  if (maxLength > 0 && text.length > maxLength) {
    return `${text.slice(0, maxLength).trimEnd()}...`;
  }
  return text;
}
