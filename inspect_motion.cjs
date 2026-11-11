#!/usr/bin/env node
'use strict';
// Parse with the app's installed Babel parser. No dependencies are downloaded.
// Output is captured by the parent; never print the app source on error.
const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');
try {
  const [project, file, purpose] = process.argv.slice(2);
  const req = createRequire(path.join(path.resolve(project), 'package.json'));
  let parse;
  try {
    const parser = req('@babel/parser');
    parse = code => parser.parse(code, { sourceType: 'unambiguous', plugins: ['jsx', ...(file.endsWith('.ts') ? ['typescript'] : [])] });
  } catch {
    try {
      if (file.endsWith('.ts')) throw new Error('TypeScript parser required');
      const parser = req('acorn');
      parse = code => parser.parse(code, { ecmaVersion: 'latest', sourceType: 'module', allowHashBang: true });
    } catch { throw new Error('プロジェクトの@babel/parserまたはacornが見つかりません。Motionを自動修正せず停止します'); }
  }
  const code = fs.readFileSync(file, 'utf8');
  const tree = parse(code);
  const matches = [];
  function walk(node) {
    if (!node || typeof node !== 'object') return;
    if (Array.isArray(node)) { for (const value of node) walk(value); return; }
    if (['ObjectProperty', 'Property'].includes(node.type) && !node.computed &&
        ((node.key.type === 'Identifier' && node.key.name === 'motionUsagePermission') ||
         (['StringLiteral', 'Literal'].includes(node.key.type) && node.key.value === 'motionUsagePermission'))) {
      matches.push(node);
    }
    for (const [key, value] of Object.entries(node)) {
      if (!['loc', 'tokens', 'comments', 'leadingComments', 'trailingComments', 'innerComments'].includes(key)) walk(value);
    }
  }
  walk(tree.program || tree);
  const falses = matches.filter(n => ['BooleanLiteral', 'Literal'].includes(n.value.type) && n.value.value === false);
  if (falses.length > 1) throw new Error('motionUsagePermission:false が複数あり、適用先を一意に特定できません');
  if (!falses.length) { process.stdout.write(JSON.stringify({changed:false})); }
  else {
    const node = falses[0].value;
    const content = code.slice(0, node.start) + JSON.stringify(purpose) + code.slice(node.end);
    parse(content);
    process.stdout.write(JSON.stringify({changed:true, content}));
  }
} catch (err) {
  // Parser exceptions can contain source snippets. Do not echo those.
  const known = typeof err.message === 'string' && (err.message.startsWith('プロジェクトの') || err.message.startsWith('motionUsagePermission:'));
  console.error(known ? err.message : 'Motion設定の構文解析に失敗しました。ソースは変更していません');
  process.exitCode = 1;
}
