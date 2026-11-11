/* macOS JXA adapter. Read-only snapshots, plus an allowlist of preferences
 * menu / preferences-close actions. NEVER clicks Verify, Deliver, or Return.
 * Every external string is argv data; no eval and no UI text as code. */
'use strict';
var BUNDLE = 'com.apple.TransporterApp';
var PREF_TITLES = ['Preferences', 'Settings', '環境設定', '設定'];
function get(fn, fallback) { try { var v = fn(); return v == null ? fallback : v; } catch (_) { return fallback; } }
function norm(s) { return String(s || '').replace(/…|\.\.\./g, '').trim(); }
function processFor(se) {
  var ps = se.applicationProcesses.whose({bundleIdentifier: BUNDLE})();
  if (ps.length !== 1) throw new Error('Transporter process not uniquely found');
  return ps[0];
}
function takeSnapshot(p) {
  var count = 0, incomplete = false;
  function scan(e, depth) {
    if (++count > 4000 || depth > 24) { incomplete = true; return null; }
    var role = get(function(){return e.role();}, '');
    if (!role) { incomplete = true; return null; }
    var secure = role === 'AXTextField' || role === 'AXSecureTextField' || role === 'AXTextArea';
    var val = secure ? '' : get(function(){return e.value();}, '');
    if (typeof val !== 'string' && typeof val !== 'number') val = '';
    var node = {role: role, subrole: get(function(){return e.subrole();}, ''),
      name: secure ? '' : get(function(){return e.name();}, ''),
      description: secure ? '' : get(function(){return e.description();}, ''),
      value: String(val).slice(0, 1500),
      enabled: get(function(){return e.enabled();}, null),
      hidden: get(function(){return e.attributes.byName('AXHidden').value();}, false),
      modal: get(function(){return e.attributes.byName('AXModal').value();}, false),
      minimized: get(function(){return e.attributes.byName('AXMinimized').value();}, false),
      children: []};
    var children;
    try { children = e.uiElements(); } catch (_) { children = []; incomplete = true; }
    for (var i=0; i<children.length && count<=4000; i++) {
      var n = scan(children[i], depth+1); if (n) node.children.push(n);
    }
    if (count>4000) incomplete = true;
    return node;
  }
  var ws=p.windows(), windows=[];
  for(var i=0;i<ws.length;i++) {var w=scan(ws[i],0);if(w)windows.push(w);}
  return {bundle_id: BUNDLE, windows: windows, complete: !incomplete, count: count};
}
function hasBlocker(s) {
  function bad(n){return n.modal === true || n.role==='AXSheet' || n.role==='AXSecureTextField' ||
    n.subrole==='AXDialog' || n.subrole==='AXSystemDialog' || n.subrole==='AXSecureTextField' || n.children.some(bad);}
  return s.windows.some(bad);
}
function run(argv) {
  try {
    var mode=argv[0] || 'snapshot';
    if(mode==='notify'){
      if(argv.length!==3)throw new Error('Invalid notification arguments');
      var a=Application.currentApplication(); a.includeStandardAdditions=true;
      a.displayNotification(argv[2], {withTitle: argv[1], soundName:'Glass'});
      return JSON.stringify({notification_requested:true});
    }
    var se=Application('System Events'), p=processFor(se);
    if(mode==='snapshot')return JSON.stringify(takeSnapshot(p));
    if(mode==='preferences'){
      if(hasBlocker(takeSnapshot(p)))throw new Error('Close Transporter login/dialog before preferences');
      Application(BUNDLE).activate();
      var bars=p.menuBars(), found=[];
      if(bars.length){var tops=bars[0].menuBarItems();
        for(var i=0;i<tops.length;i++){
          if(get(function(){return tops[i].name();},'')!=='Transporter')continue;
          var menus=tops[i].menus();
          if(!menus.length)continue;
          var items=menus[0].menuItems();
          for(var j=0;j<items.length;j++)if(PREF_TITLES.indexOf(norm(items[j].name()))>=0 && items[j].enabled()===true)found.push(items[j]);
        }
      }
      if(found.length!==1)throw new Error('Preferences menu not uniquely identified');
      found[0].click(); delay(0.6);
      return JSON.stringify(takeSnapshot(p));
    }
    if(mode==='close-preferences'){
      var ws=p.windows(), matched=[];
      for(var k=0;k<ws.length;k++)if(PREF_TITLES.indexOf(norm(ws[k].name()))>=0)matched.push(ws[k]);
      if(matched.length!==1)throw new Error('Preferences window not uniquely identified');
      var buttons=matched[0].buttons.whose({subrole:'AXCloseButton'})();
      if(buttons.length!==1 || buttons[0].enabled()!==true)throw new Error('Preferences close button not identified');
      buttons[0].click(); return JSON.stringify({closed:true});
    }
    throw new Error('Unknown mode');
  } catch(e){
    // Do not echo app UI contents, account names, or keychain details.
    return JSON.stringify({error:'macOS UI access failed', error_number: Number(e.errorNumber || 0)});
  }
}
