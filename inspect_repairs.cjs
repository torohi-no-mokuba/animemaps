#!/usr/bin/env node
'use strict';
// Pure AST planning: never execute app.config.js and never write project files.
// Uses the project's existing parser; downloads nothing and never echoes source on errors.
const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');
const crypto = require('node:crypto');
function stop(message) { const e = new Error(message); e.safe = true; throw e; }
try {
  const [project, file, requestJSON] = process.argv.slice(2);
  const request = JSON.parse(requestJSON);
  const req = createRequire(path.join(path.resolve(project), 'package.json'));
  let parse;
  try {
    const parser = req('@babel/parser');
    parse = code => parser.parse(code, {sourceType:'unambiguous', plugins:['jsx', ...(file.endsWith('.ts') ? ['typescript'] : [])]});
  } catch {
    try {
      if (file.endsWith('.ts')) throw new Error();
      const parser = req('acorn');
      parse = code => parser.parse(code, {ecmaVersion:'latest', sourceType:'module', allowHashBang:true});
    } catch { stop('設定検査用の@babel/parserまたはacornがありません。依存関係を確認してください'); }
  }
  const buffer = fs.readFileSync(file);
  const code = buffer.toString('utf8');
  const hash = crypto.createHash('sha256').update(buffer).digest('hex');
  const tree = parse(code);
  const nodes = [];
  function walk(n, parent) {
    if (!n || typeof n !== 'object') return;
    if (Array.isArray(n)) { for (const v of n) walk(v, parent); return; }
    if (typeof n.type === 'string') nodes.push({n, parent});
    for (const [k,v] of Object.entries(n)) if (!['loc','tokens','comments','leadingComments','trailingComments','innerComments'].includes(k)) walk(v,n);
  }
  walk(tree.program || tree, null);
  const key = n => !n.computed && (n.key?.type === 'Identifier' ? n.key.name : n.key?.value);
  const property = n => ['ObjectProperty','Property'].includes(n.type) && (n.kind === undefined || n.kind === 'init') && !n.method;
  const properties = name => nodes.filter(({n}) => property(n) && key(n) === name).map(x=>x.n);
  const literal = (n,value) => n && ['BooleanLiteral','StringLiteral','Literal'].includes(n.type) && n.value === value;
  const ident = (n,value) => n && n.type === 'Identifier' && n.name === value;
  const edits = [];
  const findings = [];
  if (request.firebase_ios) {
    // Only the exact known fail-closed guard plus a sole matching throw is changed.
    // Do not touch preview, other platform conditions, messages, or validator logic.
    const matches = nodes.filter(({n}) => n.type === 'IfStatement' && !n.alternate &&
      n.test.type === 'LogicalExpression' && n.test.operator === '&&' &&
      ident(n.test.left,'productionBuild') && n.test.right.type === 'UnaryExpression' && n.test.right.operator === '!' &&
      ident(n.test.right.argument,'validGoogleServicesFile') && n.consequent.type === 'BlockStatement' && n.consequent.body.length === 1 &&
      n.consequent.body[0].type === 'ThrowStatement' && n.consequent.body[0].argument.type === 'NewExpression' &&
      ident(n.consequent.body[0].argument.callee,'Error') && n.consequent.body[0].argument.arguments.length === 1 &&
      literal(n.consequent.body[0].argument.arguments[0], 'Production builds require GOOGLE_SERVICES_JSON containing a valid Firebase Android client for com.animemaps.app.')
    ).map(x=>x.n);
    if (matches.length > 1) stop('production Firebase必須判定が複数あります。自動補正先を一意に特定できません');
    if (matches.length) {
      const n = matches[0].test;
      const original = code.slice(n.start,n.end);
      edits.push({start:n.start,end:n.end,text:`(${original}) && process.env.EAS_BUILD_PLATFORM !== 'ios'`, kind:'firebase_ios_guard'});
      findings.push({kind:'firebase_ios_guard', reason:'Android専用JSONをiOSでも必須にする既知の判定'});
    }
  }
  if (request.motion) {
    if (typeof request.purpose !== 'string' || !request.purpose.trim() || /[\x00-\x1F]/.test(request.purpose) || request.purpose.length > 2000)
      stop('motion_permission_textが不正です');
    const matches = properties('motionUsagePermission').filter(n => literal(n.value, false));
    if (matches.length > 1) stop('motionUsagePermission:false が複数あります。自動補正先を一意に特定できません');
    if (matches.length) {
      const n = matches[0].value;
      edits.push({start:n.start,end:n.end,text:JSON.stringify(request.purpose),kind:'motion_false'});
      findings.push({kind:'motion_false',reason:'motionUsagePermission:false を検出'});
    }
  }
  if (request.domains) {
    // Dedupe the full existing expression, including the production/preview branch.
    // No domain values are invented, removed from the unique set, or reordered.
    const matches = properties('associatedDomains');
    if (matches.length > 1) stop('associatedDomainsの定義が複数あります。自動補正先を一意に特定できません');
    if (matches.length) {
      const p = matches[0], n = p.value;
      if (p.shorthand) stop('associatedDomainsの省略記法は自動補正しません');
      const already = n.type === 'ArrayExpression' && n.elements.length === 1 && n.elements[0]?.type === 'SpreadElement' &&
        n.elements[0].argument.type === 'NewExpression' && ident(n.elements[0].argument.callee,'Set') && n.elements[0].argument.arguments.length === 1;
      if (!already) {
        edits.push({start:n.start,end:n.end,text:`[...new Set((${code.slice(n.start,n.end)}))]`,kind:'domains_expression_dedupe'});
        findings.push({kind:'domains_expression_dedupe',reason:'実際の設定で重複を検出したため、元の式を保持したまま重複を除去'});
      }
    }
  }
  edits.sort((a,b)=>a.start-b.start);
  for (let i=1;i<edits.length;i++) if (edits[i].start < edits[i-1].end) stop('補正対象が重なっています。自動補正を中止しました');
  let content = code;
  for (const e of [...edits].reverse()) content = content.slice(0,e.start)+e.text+content.slice(e.end);
  if (edits.length) parse(content);
  process.stdout.write(JSON.stringify({changed:edits.length>0,before_sha256:hash,findings,...(edits.length?{content}: {})}));
} catch (err) {
  console.error(err.safe ? err.message : '設定の構文解析に失敗しました。ソース本文は表示せず、自動補正を中止しました');
  process.exitCode = 1;
}
