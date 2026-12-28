// Deterministic topic illustrations. They are never used as evidence or article assets.
function random(seed) {
  return () => ((seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 4294967296);
}

const cache = new Map();
const palettes = [
  ['#e4f1fe','#a3cffa','#589bed','#2361ce','#103e8d'],
  ['#e0f5ef','#96dcca','#4ebaad','#148f89','#075963'],
  ['#f2ecff','#cebcfc','#a38aef','#7658df','#44258e'],
  ['#e3f4ff','#91dcea','#54b5d9','#2575ac','#133f6c'],
  ['#ffefe0','#ffd9af','#f5ae73','#e27840','#803818'],
];

function paint(type, tint, seed) {
  const c = document.createElement('canvas');
  c.width = 540; c.height = 420;
  const g = c.getContext('2d'), r = random(seed), p = palettes[tint], pi = Math.PI;
  g.scale(3,3);
  function path(points, fill, stroke, width=.54) {
    g.beginPath();
    points.forEach(([x,y],i) => i ? g.lineTo(x,y) : g.moveTo(x,y));
    if(fill){g.closePath();g.fillStyle=fill;g.fill();}
    if(stroke){g.lineWidth=width;g.strokeStyle=stroke;g.stroke();}
  }
  function dot(x,y,rad,color) {
    g.beginPath(); g.arc(x,y,rad,0,2*pi); g.fillStyle=color;g.fill();
  }
  function blend(a,b,y=140) {
    const grad = g.createLinearGradient(0,0,0,y);
    grad.addColorStop(0,a);grad.addColorStop(1,b);return grad;
  }
  g.fillStyle=blend(p[0],'#ffffff');g.fillRect(0,0,180,140);
  const phase = r()*5;
  if(type === 'terrain'){
    // Isometric relief, drawn back to front. Peaks and contour lines share one elevation function.
    const height = (x,y) => {
      const u = x+y*.38, v = y-x*.15;
      return 6*Math.sin(.101*u+.045*v+phase) + 2*Math.cos(v*.26+.09*u)
        + 4*Math.sin(.17*v+.035*u) + 1.2*Math.cos(.31*u+.26*v)
        + 55*Math.exp(-((x-106)**2/900 + (y-50)**2/340))
        + 31*Math.exp(-((x-42)**2/680+(y-44)**2/420))
        + 36*Math.exp(-((x-145)**2/600+(y-85)**2/300));
    };
    dot(138,25,14,'#ffffffcc');
    for(let y=-8;y<140;y+=1.36) {
      let top=[];
      for(let x=-3;x<=184;x+=1) top.push([x,34+y-height(x,y)]);
      path([...top,[184,196],[-3,196]],y<27?p[1]:y<52?p[2]:y<73?p[3]:p[4]);
      path(top,null,y<26?'#ffffff9f':'#ffffffaf',.49);
      for(let x=1;x<top.length;x+=4){
        path([top[x],[top[x][0],top[x][1]+3]],null,'#ffffff78',.27);
      }
    }
  } else if(type === 'city'){
    const iso = (x,y,h=0) => [88+(x-y)*10,12+(x+y)*5-h];
    for(let i=-12;i<27;i++){
      path([iso(i,-11),iso(i,27)],null,p[1],.48);
      path([iso(-11,i),iso(27,i)],null,p[1],.48);
    }
    for(let line=0;line<28;line++)for(let i=-6;i<22;i++){
      const j=line-i;
      const d=Math.hypot(7-i,7-j);
      if(d>9 || i===4 || j===9 || r()<.12) continue;
      const h=3+r()**1.6*(1+49*Math.exp(-d*d/23));
      const [a,b,c,d0]=[[i,j],[i+.78,j],[i+.78,j+.78],[i,j+.78]];
      const roof = [a,b,c,d0].map(([u,v])=>iso(u,v,h));
      const dark=h>20;
      path([roof[1],roof[2],iso(...c),iso(...b)], dark?p[4]:p[2],'white',.3);
      path([roof[2],roof[3],iso(...d0),iso(...c)], dark?p[3]:p[1],'white',.3);
      path(roof,dark?p[1]:'#ffffff',p[2],.3);
      for(let z=2;z<h-2;z+=2.2)path([iso(...c,z),iso(...d0,z)],null,'#ffffff9c',.48);
    }
    for(let i=0;i<6;i++){
      const x=r()*160+10,y=r()*70+10;
      dot(x,y,4,'#ffffff94');dot(x,y,2,p[3]);
      path([[x,y],[x,y+21]],null,p[3]);
    }
  } else if(type === 'cloud'){
    // A folded point surface inspired by embedding projections.
    for(let j=0;j<58;j++){
      const points=[];
      for(let i=-90;i<190;i++){
        const x=i+1.1*j;
        const y=31+1.38*j+20*Math.sin(x*.037+phase+.045*j)+10*Math.cos(x*.049-.04*j);
        points.push([x,y]);
      }
      path(points,null,p[j<14?2:j<42?3:4],.62);
      for(let i=0;i<52;i++){
        const [x,y]=points[~~(r()*points.length)];
        dot(x,y+(r()-.5)*28,r()*.74,p[2]);
      }
    }
  } else {
    // Stacked map sheets, with a river, plots, contour lines and survey marks.
    for(let layer=0;layer<3;layer++){
      g.save();g.translate(90,107-layer*22);g.transform(.83,.395,-.83,.395,0,0);
      const bounds=[[-52,-52],[52,-52],[52,52],[-52,52]];
      path(bounds,p[layer===2?0:4-layer],p[4],1.2);
      g.clip();
      for(let i=-50;i<55;i+=4) {
        path([[-60,i],[60,i]],null,layer===2?p[1]:p[2]);
        path([[i,-60],[i,60]],null,layer===2?p[1]:p[2]);
      }
      for(let j=0;j<24;j++){
        const t=j*2.5;
        const points=Array.from({length:130},(_,i)=>{
          const a=i*pi/64,b=6*Math.cos(a*3+phase)+Math.sin(a*6)*2+t;
          return [b*Math.cos(a)-19,b*Math.sin(a)+13];
        });
        path(points,null,layer===2?p[2]:'white',.58);
      }
      let river=Array.from({length:150},(_,i)=>[13*Math.sin(i*.06+phase)+.23*i-6,i-68]);
      path(river,null,layer===2?p[3]:p[1],5);
      for(let i=0;i<16;i++)dot(r()*90-45,r()*90-45,r()*1.6+.6,layer===2?p[4]:p[0]);
      g.restore();
    }
    for(const x of [4,176,90]){g.setLineDash([1.5,2]);path([[x,x===90?104:62],[x,x===90?147:113]],null,p[4]);}
  }
  const img=g.getImageData(0,0,540,420);
  for(let i=0;i<img.data.length;i+=4){
    const n=r()*12-6;
    for(let k=0;k<3;k++)img.data[i+k]+=n;
  }
  g.putImageData(img,0,0);
  return c;
}

export function illustrate(root, papers) {
  root.querySelectorAll('canvas[data-art]').forEach(canvas => {
    const paper = papers.get(canvas.dataset.art);
    const seed=Array.from(paper.uid).reduce((n,c)=>Math.imul(n,31)+c.charCodeAt(0)|0,19)>>>0;
    const index = Number(canvas.dataset.index);
    const type = ({geosql:'map',crowdsim:'city',natcities:'city',georep:'terrain',codegen:'cloud'})[paper.track || 'geosql'] || 'terrain';
    const motif = index%4===0 ? 'terrain' : type;
    const tint = [0,1,2,3,4][index%5];
    const key = [motif, tint, seed%4].join('-');
    if(!cache.has(key))cache.set(key,paint(motif,tint,seed%4+150));
    canvas.getContext('2d').drawImage(cache.get(key),0,0);
  });
}
