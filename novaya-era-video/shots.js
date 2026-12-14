const {chromium}=require('playwright');
(async()=>{const b=await chromium.launch();const p=await b.newPage({viewport:{width:1080,height:1920}});
p.on('pageerror',e=>console.log('ERR',e.message));
await p.goto('file://'+__dirname+'/index.html');await p.evaluate(()=>window.ready);
const frames=process.argv.slice(3).map(Number);
for(const f of frames){await p.evaluate(f=>renderFrame(f),f);await p.screenshot({path:process.argv[2]+'/f'+String(f).padStart(4,'0')+'.jpg',type:'jpeg',quality:80});}
await b.close();})();
