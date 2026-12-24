#!/usr/bin/env node
// Pelican has one version: the viewer and every package in it declare the
// same one, and a release tag is that version with a "v" in front.
//
//   node scripts/check-versions.mjs           the packages agree with each other
//   node scripts/check-versions.mjs v0.1.0    ... and with this tag
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';

const root = join(import.meta.dirname, '..');
const read = (file) => JSON.parse(readFileSync(join(root, file), 'utf8'));

const expected = read('package.json').version;
const problems = [];

for (const dir of readdirSync(join(root, 'packages')).sort()) {
  let pkg;
  try {
    pkg = read(join('packages', dir, 'package.json'));
  } catch {
    continue; // not a package
  }
  if (pkg.version !== expected) {
    problems.push(`packages/${dir}/package.json is ${pkg.version}, package.json is ${expected}`);
  }
}

const tag = process.argv[2];
if (tag !== undefined) {
  if (!/^v\d+\.\d+\.\d+$/.test(tag)) {
    problems.push(`"${tag}" is not a release tag: expected vMAJOR.MINOR.PATCH`);
  } else if (tag !== `v${expected}`) {
    problems.push(`the tag is ${tag}, package.json is ${expected} (expected the tag v${expected})`);
  }
}

if (problems.length > 0) {
  console.error(problems.join('\n'));
  console.error(
    '\nSet every version at once, in digital-viewer:\n' +
      '  npm version <version> --workspaces --include-workspace-root --no-git-tag-version'
  );
  process.exit(1);
}
console.log(`version ${expected}${tag === undefined ? '' : `, tag ${tag}`}: consistent`);
