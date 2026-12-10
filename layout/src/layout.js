import { layoutProcess } from 'bpmn-auto-layout';
import { BpmnModdle } from 'bpmn-moddle';

const epsilon = 0.01;
const segments = points => points.slice(1).map((point,i) => [points[i],point]);

function coincident([a,b],[c,d],minimum=24) {
  if (Math.abs(a.y-b.y)<epsilon && Math.abs(c.y-d.y)<epsilon && Math.abs(a.y-c.y)<epsilon) {
    return Math.min(Math.max(a.x,b.x),Math.max(c.x,d.x))-Math.max(Math.min(a.x,b.x),Math.min(c.x,d.x)) > minimum;
  }
  if (Math.abs(a.x-b.x)<epsilon && Math.abs(c.x-d.x)<epsilon && Math.abs(a.x-c.x)<epsilon) {
    return Math.min(Math.max(a.y,b.y),Math.max(c.y,d.y))-Math.max(Math.min(a.y,b.y),Math.min(c.y,d.y)) > minimum;
  }
  return false;
}

function crossesShape([a,b],shape) {
  const box=shape.bounds;
  if (Math.abs(a.y-b.y)<epsilon) return a.y>box.y+epsilon && a.y<box.y+box.height-epsilon &&
    Math.max(a.x,b.x)>box.x+epsilon && Math.min(a.x,b.x)<box.x+box.width-epsilon;
  if (Math.abs(a.x-b.x)<epsilon) return a.x>box.x+epsilon && a.x<box.x+box.width-epsilon &&
    Math.max(a.y,b.y)>box.y+epsilon && Math.min(a.y,b.y)<box.y+box.height-epsilon;
  // Imported routes can contain a diagonal segment. Clip it against the
  // interior instead of treating every diagonal as an obstruction.
  let low=0,high=1;
  for (const [from,to,min,max] of [[a.x,b.x,box.x+epsilon,box.x+box.width-epsilon],
    [a.y,b.y,box.y+epsilon,box.y+box.height-epsilon]]) {
    const delta=to-from;
    const limits=[(min-from)/delta,(max-from)/delta].sort((x,y)=>x-y);
    low=Math.max(low,limits[0]);high=Math.min(high,limits[1]);
  }
  return low<high && high>0 && low<1;
}

const routeLength = points => segments(points).reduce((sum,[a,b])=>sum+Math.abs(a.x-b.x)+Math.abs(a.y-b.y),0);

function compact(points) {
  const result=[];
  for (const point of points) {
    if (result.length && point.x===result.at(-1).x && point.y===result.at(-1).y) continue;
    while(result.length>1) {
      const a=result.at(-2),b=result.at(-1);
      if ((a.x===b.x && b.x===point.x && (b.y-a.y)*(point.y-b.y)>=0) ||
          (a.y===b.y && b.y===point.y && (b.x-a.x)*(point.x-b.x)>=0)) result.pop();
      else break;
    }
    result.push(point);
  }
  return result;
}

function stub(point,neighbor) {
  const dx=neighbor.x-point.x,dy=neighbor.y-point.y;
  return Math.abs(dx)>=Math.abs(dy) ? {x:point.x+Math.sign(dx)*12,y:point.y} : {x:point.x,y:point.y+Math.sign(dy)*12};
}

// A bounded orthogonal visibility grid handles routes whose straight outer
// corridors cross intervening tasks. Crossings are allowed; shared long
// segments and routes through a solid shape are forbidden.
function gridRoute(start,end,shapes,unrelated,margin) {
  const region={left:Math.min(start.x,end.x)-margin,right:Math.max(start.x,end.x)+margin,
    top:Math.min(start.y,end.y)-margin,bottom:Math.max(start.y,end.y)+margin};
  const nearShapes=shapes.filter(({bounds:b})=>b.x<region.right && b.x+b.width>region.left &&
    b.y<region.bottom && b.y+b.height>region.top);
  const nearRoutes=unrelated.filter(other=>segments(other.points).some(([a,b])=>
    Math.max(a.x,b.x)>=region.left && Math.min(a.x,b.x)<=region.right &&
    Math.max(a.y,b.y)>=region.top && Math.min(a.y,b.y)<=region.bottom));
  const xs=[start.x,end.x,region.left,region.right],ys=[start.y,end.y,region.top,region.bottom];
  for (const {bounds:b} of nearShapes) {
    xs.push(b.x-16,b.x+b.width+16);ys.push(b.y-16,b.y+b.height+16);
  }
  for (const {points} of nearRoutes) for (const p of points) {
    xs.push(p.x-18,p.x+18);ys.push(p.y-18,p.y+18);
  }
  const unique=(values,min,max)=>[...new Set(values.filter(v=>v>=min && v<=max))].sort((a,b)=>a-b);
  const x=unique(xs,region.left,region.right),y=unique(ys,region.top,region.bottom),width=x.length;
  if (width*y.length>16000) return;
  const point=id=>({x:x[id%width],y:y[Math.floor(id/width)]});
  const indexes=[x.indexOf(start.x),y.indexOf(start.y),x.indexOf(end.x),y.indexOf(end.y)];
  if(indexes.some(i=>i<0))return;
  const first=indexes[1]*width+indexes[0],last=indexes[3]*width+indexes[2];
  const distance=new Map([[first,0]]),parent=new Map(),blocked=new Map(),heap=[];
  const push=item=>{heap.push(item);let i=heap.length-1;while(i){const p=(i-1)>>1;if(heap[p][0]<=item[0])break;heap[i]=heap[p];i=p;}heap[i]=item;};
  const pop=()=>{const result=heap[0],tail=heap.pop();if(heap.length){let i=0;while(2*i+1<heap.length){let c=2*i+1;if(c+1<heap.length&&heap[c+1][0]<heap[c][0])c++;if(heap[c][0]>=tail[0])break;heap[i]=heap[c];i=c;}heap[i]=tail;}return result;};
  const estimate=p=>Math.abs(p.x-end.x)+Math.abs(p.y-end.y);
  push([estimate(start),first,0]);let visited=0;
  while(heap.length && visited++<24000) {
    const [,id,cost]=pop();if(distance.get(id)!==cost)continue;
    if(id===last){const path=[];for(let n=id;n!==undefined;n=parent.get(n))path.push(point(n));return path.reverse();}
    const p=point(id),col=id%width,row=Math.floor(id/width);
    const neighbors=[...(col>0?[id-1]:[]),...(col+1<width?[id+1]:[]),...(row>0?[id-width]:[]),...(row+1<y.length?[id+width]:[])];
    for(const next of neighbors){
      const q=point(next),key=Math.min(id,next)+':'+Math.max(id,next);
      if(!blocked.has(key))blocked.set(key,nearShapes.some(s=>crossesShape([p,q],s)) || nearRoutes.some(other=>segments(other.points).some(seg=>coincident([p,q],seg,epsilon))));
      if(blocked.get(key))continue;
      const newCost=cost+Math.abs(p.x-q.x)+Math.abs(p.y-q.y)+1;
      if(newCost>=(distance.get(next)??Infinity))continue;
      distance.set(next,newCost);parent.set(next,id);push([newCost+estimate(q),next,newCost]);
    }
  }
}

// Shapes and graph semantics are immutable. Repair coincident routes and routes
// through solid shapes; short shared docking stems remain. Nearby corridors are
// tried before bounded visibility grids and then outer diagram corridors.
export function separateRoutes(definitions,moddle) {
  const warnings=[];
  for (const diagram of definitions.diagrams || []) {
    const elements=diagram.plane?.planeElement || [];
    const shapes=elements.filter(el=>el.$type==='bpmndi:BPMNShape' && el.bounds &&
      el.bpmnElement && !['bpmn:Lane','bpmn:Participant'].includes(el.bpmnElement.$type));
    const edges=elements.filter(el=>el.$type==='bpmndi:BPMNEdge' && el.waypoint?.length>=2);
    if (!shapes.length) continue;
    const minY=Math.min(...shapes.map(s=>s.bounds.y));
    const maxY=Math.max(...shapes.map(s=>s.bounds.y+s.bounds.height));
    const minX=Math.min(...shapes.map(s=>s.bounds.x));
    const maxX=Math.max(...shapes.map(s=>s.bounds.x+s.bounds.width));
    const placed=[];
    for (const edge of edges) {
      const original=edge.waypoint.map(p=>({x:p.x,y:p.y}));
      const unrelated=placed.filter(other=>other.edge.bpmnElement.sourceRef!==edge.bpmnElement.sourceRef &&
        other.edge.bpmnElement.targetRef!==edge.bpmnElement.targetRef);
      const overlaps=points=>segments(points).some(seg=>unrelated.some(other=>segments(other.points).some(s=>coincident(seg,s))));
      const obstructed=points=>segments(points).some(seg=>shapes.some(s=>crossesShape(seg,s)));
      const distance=Math.abs(original[0].x-original.at(-1).x)+Math.abs(original[0].y-original.at(-1).y);
      const excessiveDetour=routeLength(original)>distance*2+120;
      if (overlaps(original) || obstructed(original) || excessiveDetour) {
        const a=original[0],b=original.at(-1),s=stub(a,original[1]),t=stub(b,original.at(-2));
        const valid=points=>!overlaps(points) && !obstructed(points);
        const local=[
          [a,s,{x:s.x,y:t.y},t,b], [a,s,{x:t.x,y:s.y},t,b]
        ];
        const nearby=(axis)=>[...new Set([s[axis],t[axis],(s[axis]+t[axis])/2,
          ...original.slice(1,-1).slice(0,10).flatMap(p=>[p[axis]-18,p[axis]+18])])];
        local.push(...nearby('y').map(y=>[a,s,{x:s.x,y},{x:t.x,y},t,b]),
          ...nearby('x').map(x=>[a,s,{x,y:s.y},{x,y:t.y},t,b]));
        let replacement=local.map(compact).sort((one,two)=>routeLength(one)-routeLength(two)).find(valid);
        for (const margin of [64,160,384]) {
          if (replacement) break;
          const path=gridRoute(s,t,shapes,unrelated,margin);
          const candidate=path && compact([a,...path,b]);
          if(candidate && valid(candidate)) replacement=candidate;
        }
        for (let index=0;index<64 && !replacement;index++) {
          const offset=30+index*18;
          const candidates=[minY-offset,maxY+offset].map(y=>[a,s,{x:s.x,y},{x:t.x,y},t,b]);
          candidates.push(...[minX-offset,maxX+offset].map(x=>[a,s,{x,y:s.y},{x,y:t.y},t,b]));
          replacement=candidates.map(compact).sort((one,two)=>routeLength(one)-routeLength(two)).find(valid);
        }
        if (replacement && (!excessiveDetour || overlaps(original) || obstructed(original) || routeLength(replacement)<routeLength(original))) {
          edge.waypoint=replacement.map(point=>moddle.create('dc:Point',point));
        } else warnings.push({code:'DI_ROUTING_UNRESOLVED',element_ids:[edge.bpmnElement.id]});
      }
      placed.push({edge,points:edge.waypoint.map(p=>({x:p.x,y:p.y}))});
    }
  }
  return warnings;
}

export async function layoutXml(xml) {
  const raw=await layoutProcess(xml);
  const laidOut=typeof raw==='string'?raw:raw.xml;
  const moddle=new BpmnModdle();
  const {rootElement,warnings:parseWarnings}=await moddle.fromXML(laidOut);
  if (parseWarnings.length) throw new Error('BPMN_LAYOUT_PARSE_WARNINGS');
  const warnings=separateRoutes(rootElement,moddle);
  const result=await moddle.toXML(rootElement,{format:true});
  return {xml:result.xml,warnings};
}
