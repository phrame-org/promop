import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const readJson = (rel: string) => JSON.parse(fs.readFileSync(path.join(root, rel), 'utf8'));
const sha256 = (file: string) => createHash('sha256').update(fs.readFileSync(file)).digest('hex');

function stable(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(stable);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value as Record<string, unknown>)
      .sort(([left], [right]) => left.localeCompare(right))
      .map(([key, item]) => [key, stable(item)]));
  }
  return value;
}

function projection(items: Array<Record<string, unknown>>) {
  return items
    .map((item) => {
      const copy: Record<string, unknown> = { ...item };
      delete copy.line;
      delete copy.provider_resolution;
      return copy;
    })
    .map((item) => JSON.stringify(stable(item)))
    .sort();
}

describe('frontend provider inventory', () => {
  it('matches the checked-in parsed controls and constants without requiring comment edits', () => {
    const config = readJson('omop_core/data/field_inventory_frontend_providers.json');
    for (const rule of config.rules) {
      for (const [file, digest] of Object.entries(rule.sources as Record<string, string>)) {
        expect(sha256(path.join(root, file)), file).toBe(digest);
      }
    }
    const fresh = JSON.parse(execFileSync(
      'node',
      [path.join(root, 'scripts/inventory-frontend-options.cjs'), root],
      { encoding: 'utf8', maxBuffer: 10 * 1024 * 1024 },
    ));
    const manifest = readJson('docs/field-mapping-inventory/manifest.json');
    expect(projection(fresh.constants)).toEqual(projection(manifest.frontend.constants));
    expect(projection(fresh.controls)).toEqual(projection(manifest.frontend.controls));
    expect(projection(fresh.unresolved)).toEqual(projection(manifest.frontend.unresolved));
  });
});
