import { test } from 'node:test';
import assert from 'node:assert/strict';
import { layoutProcess } from 'bpmn-auto-layout';
import { BpmnModdle } from 'bpmn-moddle';
import { separateRoutes } from '../src/layout.js';

const xml = `<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" id="Definitions_1" targetNamespace="http://example.com">
  <bpmn:process id="Process_1" isExecutable="false">
    <bpmn:startEvent id="Start_1"><bpmn:outgoing>Flow_1</bpmn:outgoing></bpmn:startEvent>
    <bpmn:task id="Task_1" name="Review"><bpmn:incoming>Flow_1</bpmn:incoming><bpmn:outgoing>Flow_2</bpmn:outgoing></bpmn:task>
    <bpmn:endEvent id="End_1"><bpmn:incoming>Flow_2</bpmn:incoming></bpmn:endEvent>
    <bpmn:sequenceFlow id="Flow_1" sourceRef="Start_1" targetRef="Task_1"/><bpmn:sequenceFlow id="Flow_2" sourceRef="Task_1" targetRef="End_1"/>
  </bpmn:process>
</bpmn:definitions>`;

test('auto layout adds plane, shapes and edges to semantic BPMN', async () => {
  const result = await layoutProcess(xml);
  const laidOut = typeof result === 'string' ? result : result.xml;
  const warnings = typeof result === 'string' ? [] : (result.warnings || []);
  assert.match(laidOut, /BPMNDiagram/);
  assert.match(laidOut, /BPMNShape/);
  assert.match(laidOut, /BPMNEdge/);
  assert.deepEqual(warnings, []);
});

test('coincident routes separate without changing endpoints, conditions or shapes', () => {
 const moddle=new BpmnModdle();
 const nodes=[0,1,2,3].map(i=>({id:'N'+i,$type:'bpmn:Task'}));
 const shapes=nodes.map((n,i)=>({$type:'bpmndi:BPMNShape',bpmnElement:n,bounds:{x:i%2*400,y:Math.floor(i/2)*200,width:100,height:80}}));
 const edge=(id,source,target,points)=>({$type:'bpmndi:BPMNEdge',bpmnElement:{id,sourceRef:source,targetRef:target,conditionExpression:{body:id}},waypoint:points.map(([x,y])=>({x,y}))});
 const first=edge('F1',nodes[0],nodes[1],[[100,40],[200,40],[200,120],[380,120],[380,40],[400,40]]);
 const second=edge('F2',nodes[2],nodes[3],[[100,240],[200,240],[200,120],[380,120],[380,240],[400,240]]);
 const definition={diagrams:[{plane:{planeElement:[...shapes,first,second]}}]};
 const semantics=JSON.stringify(second.bpmnElement),bounds=JSON.stringify(shapes);
 const before=second.waypoint.map(p=>({...p}));
 assert.deepEqual(separateRoutes(definition,moddle),[]);
 assert.notDeepEqual(second.waypoint.map(p=>({x:p.x,y:p.y})),before);
 assert.deepEqual({x:second.waypoint[0].x,y:second.waypoint[0].y},before[0]);
 assert.deepEqual({x:second.waypoint.at(-1).x,y:second.waypoint.at(-1).y},before.at(-1));
 assert.equal(JSON.stringify(second.bpmnElement),semantics);assert.equal(JSON.stringify(shapes),bounds);
});

test('alpha layout emits BPMN DI for lanes and a conditional XOR', async () => {
  const input = `<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" id="D" targetNamespace="urn:test">
  <bpmn:process id="P">
    <bpmn:laneSet id="LS"><bpmn:lane id="L1" name="Requester"><bpmn:flowNodeRef>T1</bpmn:flowNodeRef><bpmn:flowNodeRef>T2</bpmn:flowNodeRef></bpmn:lane><bpmn:lane id="L2" name="Approver"><bpmn:flowNodeRef>T3</bpmn:flowNodeRef></bpmn:lane></bpmn:laneSet>
    <bpmn:startEvent id="S"><bpmn:outgoing>F1</bpmn:outgoing></bpmn:startEvent>
    <bpmn:task id="T1" name="Submit"><bpmn:incoming>F1</bpmn:incoming><bpmn:outgoing>F2</bpmn:outgoing></bpmn:task>
    <bpmn:task id="T3" name="Review"><bpmn:incoming>F2</bpmn:incoming><bpmn:outgoing>F3</bpmn:outgoing></bpmn:task>
    <bpmn:exclusiveGateway id="G" name="Approved?"><bpmn:incoming>F3</bpmn:incoming><bpmn:outgoing>F4</bpmn:outgoing><bpmn:outgoing>F5</bpmn:outgoing></bpmn:exclusiveGateway>
    <bpmn:task id="T2" name="Accept"><bpmn:incoming>F4</bpmn:incoming><bpmn:outgoing>F6</bpmn:outgoing></bpmn:task>
    <bpmn:task id="T4" name="Reject"><bpmn:incoming>F5</bpmn:incoming><bpmn:outgoing>F7</bpmn:outgoing></bpmn:task>
    <bpmn:endEvent id="E"><bpmn:incoming>F6</bpmn:incoming><bpmn:incoming>F7</bpmn:incoming></bpmn:endEvent>
    <bpmn:sequenceFlow id="F1" sourceRef="S" targetRef="T1"/><bpmn:sequenceFlow id="F2" sourceRef="T1" targetRef="T3"/><bpmn:sequenceFlow id="F3" sourceRef="T3" targetRef="G"/>
    <bpmn:sequenceFlow id="F4" name="Yes" sourceRef="G" targetRef="T2"><bpmn:conditionExpression xsi:type="bpmn:tFormalExpression">approved</bpmn:conditionExpression></bpmn:sequenceFlow>
    <bpmn:sequenceFlow id="F5" name="No" sourceRef="G" targetRef="T4"><bpmn:conditionExpression xsi:type="bpmn:tFormalExpression">rejected</bpmn:conditionExpression></bpmn:sequenceFlow>
    <bpmn:sequenceFlow id="F6" sourceRef="T2" targetRef="E"/><bpmn:sequenceFlow id="F7" sourceRef="T4" targetRef="E"/>
  </bpmn:process></bpmn:definitions>`;
  const result = await layoutProcess(input);
  const laidOut = typeof result === 'string' ? result : result.xml;
  const warnings = typeof result === 'string' ? [] : (result.warnings || []);
  assert.match(laidOut, /bpmnElement="L1"/);
  assert.match(laidOut, /bpmnElement="L2"/);
  assert.match(laidOut, /bpmnElement="G"/);
  assert.match(laidOut, /bpmnElement="F5"/);
  assert.deepEqual(warnings, []);
});

test('a local obstruction does not send its route around a distant part of the diagram', () => {
  const moddle=new BpmnModdle();
  const nodes=['source','target','obstacle','distant'].map(id=>({id,$type:'bpmn:Task'}));
  const bounds=[{x:0,y:0,width:100,height:80},{x:400,y:0,width:100,height:80},
    {x:180,y:0,width:100,height:80},{x:6000,y:4000,width:100,height:80}];
  const shapes=nodes.map((node,i)=>({$type:'bpmndi:BPMNShape',bpmnElement:node,bounds:bounds[i]}));
  const flow={id:'flow',sourceRef:nodes[0],targetRef:nodes[1],conditionExpression:{body:'approved'}};
  const edge={$type:'bpmndi:BPMNEdge',bpmnElement:flow,waypoint:[{x:100,y:40},{x:400,y:40}]};
  const before=JSON.stringify(shapes),semantics=JSON.stringify(flow);
  assert.deepEqual(separateRoutes({diagrams:[{plane:{planeElement:[...shapes,edge]}}]},moddle),[]);
  const points=edge.waypoint;
  assert.deepEqual({x:points[0].x,y:points[0].y},{x:100,y:40});
  assert.deepEqual({x:points.at(-1).x,y:points.at(-1).y},{x:400,y:40});
  const length=points.slice(1).reduce((sum,p,i)=>sum+Math.abs(p.x-points[i].x)+Math.abs(p.y-points[i].y),0);
  assert.ok(length<550,`Local route unexpectedly long: ${length}`);
  for(let i=1;i<points.length;i++) {
    const a=points[i-1],b=points[i];
    assert.ok(a.x===b.x||a.y===b.y);
    if(a.y===b.y) assert.ok(!(a.y>0&&a.y<80&&Math.max(a.x,b.x)>180&&Math.min(a.x,b.x)<280));
    if(a.x===b.x) assert.ok(!(a.x>180&&a.x<280&&Math.max(a.y,b.y)>0&&Math.min(a.y,b.y)<80));
  }
  assert.equal(JSON.stringify(shapes),before);assert.equal(JSON.stringify(flow),semantics);
});

test('an unobstructed return route avoids unnecessary empty space', () => {
  const moddle=new BpmnModdle();
  const nodes=['a','b'].map(id=>({id,$type:'bpmn:Task'}));
  const shapes=nodes.map((node,i)=>({$type:'bpmndi:BPMNShape',bpmnElement:node,bounds:{x:i*300,y:0,width:100,height:80}}));
  const flow={id:'return',sourceRef:nodes[1],targetRef:nodes[0],conditionExpression:{body:'Исправление'}};
  const edge={$type:'bpmndi:BPMNEdge',bpmnElement:flow,waypoint:[{x:300,y:40},{x:280,y:40},{x:280,y:1800},{x:120,y:1800},{x:120,y:40},{x:100,y:40}]};
  const shapesBefore=JSON.stringify(shapes),flowBefore=JSON.stringify(flow);
  assert.deepEqual(separateRoutes({diagrams:[{plane:{planeElement:[...shapes,edge]}}]},moddle),[]);
  const points=edge.waypoint;
  assert.deepEqual({x:points[0].x,y:points[0].y},{x:300,y:40});
  assert.deepEqual({x:points.at(-1).x,y:points.at(-1).y},{x:100,y:40});
  assert.ok(Math.max(...points.map(p=>p.y))<160);
  assert.equal(JSON.stringify(shapes),shapesBefore);assert.equal(JSON.stringify(flow),flowBefore);
});
