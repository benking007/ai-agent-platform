export function toolGroup(name) {
  if (/send_im_message|send_email/.test(name)) return 'messaging';
  if (/schedule|alert|automation|propose_task/.test(name)) return 'tasks';
  if (/library|memo|memory/.test(name)) return 'knowledge';
  if (/^mcp_/.test(name)) return 'connections';
  return 'data';
}
export function splitTools(value) { return [...new Set(value.split(/[\s,]+/).filter(Boolean))]; }

export function filterOfficialSkills(items, query) {
  const rows = Array.isArray(items) ? items : [];
  const needle = String(query || '').trim().toLowerCase();
  if (!needle) return rows;
  return rows.filter((row) => `${row?.name || ''} ${row?.description || ''}`.toLowerCase().includes(needle));
}

export function draftContent(name, description, instructions) {
  return `---\nname: ${name}\ndescription: ${JSON.stringify(description)}\n---\n\n# ${name}\n\n${instructions}\n`;
}

export function skillError(error, t) {
  const message = String(error?.message || error || '');
  const patterns = [
    [/Unsupported|not supported|Only UTF-8|non-UTF-8|Encrypted|links and special|Linked resources/i, 'skills.error.unsupported'],
    [/size limit|too large|exceeds|2 MB|decompression limit/i, 'skills.error.size'],
    [/frontmatter|YAML|description and instructions|description and|Skill name|ZIP must contain|Empty package|Invalid ZIP|package directory|unsafe.*path|invalid package path|Hidden files/i, 'skills.error.format'],
    [/Unknown or unsupported required tool|Tools exceed|not authorized for this Bot/i, 'skills.error.tools'],
    [/Only reviewed versions|review already|Version is not ready/i, 'skills.error.review'],
    [/Skill changed|hash mismatch/i, 'skills.error.conflict'],
    [/limit reached/i, 'skills.error.quota'],
    [/draft generation unavailable/i, 'skills.error.generate'],
    [/not assigned to this Bot/i, 'skills.error.creator'],
  ];
  const found = patterns.find(([pattern]) => pattern.test(message));
  return found ? t(found[1]) : message;
}
