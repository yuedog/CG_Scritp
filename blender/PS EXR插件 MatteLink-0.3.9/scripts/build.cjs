const path=require('path');
const root=path.resolve(__dirname,'..');
require('esbuild').buildSync({entryPoints:[path.join(root,'src/index.js')],outfile:path.join(root,'plugin/engine.js'),bundle:true,format:'iife',globalName:'MatteEngine',platform:'browser',target:'es2020',legalComments:'eof'});
