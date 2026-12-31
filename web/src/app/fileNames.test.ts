import { expect, it } from 'vitest';

// Windows reads Readiness.tsx and readiness.ts as one name, so './Readiness' opened the wrong file and the app could
// not be built there (31 Dec 2026, nine pairs). GitHub builds on Linux and would never notice.
it('no two source files differ only by capital letters', () => {
  const byName = new Map<string, string[]>();
  for (const path of Object.keys(import.meta.glob('/src/**/*.{ts,tsx}'))) {
    const name = path.replace(/\.tsx?$/, '');
    byName.set(name.toLowerCase(), [...(byName.get(name.toLowerCase()) ?? []), name]);
  }
  expect(byName.size).toBeGreaterThan(100);
  expect([...byName.values()].filter((names) => names.length > 1)).toEqual([]);
});
