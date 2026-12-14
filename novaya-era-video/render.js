const {chromium}=require('playwright'); const {spawn}=require('child_process');
const [a,b,out]=[+process.argv[2],+process.argv[3],process.argv[4]];
(async()=>{const br=await chromium.launch();const p=await br.newPage({viewport:{width:1080,height:1920}});
p.on('pageerror',e=>console.log('ERR',e.message));
await p.goto('file://'+__dirname+'/index.html');await p.evaluate(()=>window.ready);
const ff=spawn('ffmpeg',['-y','-loglevel','error','-f','image2pipe','-framerate','30','-c:v','mjpeg','-i','-','-c:v','libx264','-preset','medium','-crf','12','-pix_fmt','yuv420p','-r','30',out],{stdio:['pipe','inherit','inherit']});
for(let f=a;f<b;f++){await p.evaluate(f=>renderFrame(f),f);const buf=await p.screenshot({type:'jpeg',quality:96});
 if(!ff.stdin.write(buf)) await new Promise(r=>ff.stdin.once('drain',r)); if(f%100===0) console.log(out,f);}
ff.stdin.end(); await new Promise(r=>ff.on('close',r)); await br.close();})();
