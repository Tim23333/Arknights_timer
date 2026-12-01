/** Normalize the screenshot viewport, never production layout. In Chromium,
 * scrollIntoViewIfNeeded may leave a matrix a few CSS pixels off its left edge. */
async function normalizeHorizontalScroll(page) {
  return page.evaluate(async () => {
    const roots=[];
    function visit(root){roots.push(root);for(const node of root.querySelectorAll('*'))if(node.shadowRoot)visit(node.shadowRoot);}
    visit(document);
    const nodes=[...new Set(roots.flatMap(root=>[...root.querySelectorAll('*')]))]
      .filter(node=>node.scrollWidth>node.clientWidth+1||node.scrollLeft!==0);
    const rect=node=>{const box=node.getBoundingClientRect();return {left:box.left,top:box.top,width:box.width,height:box.height};};
    const measure=()=>nodes.map((node,index)=>({index,id:node.id,className:typeof node.className==='string'?node.className:'',
      scrollLeft:node.scrollLeft,scrollTop:node.scrollTop,scrollWidth:node.scrollWidth,clientWidth:node.clientWidth,rect:rect(node)}));
    const before=measure();
    for(const node of nodes)node.scrollTo({left:0,top:node.scrollTop,behavior:'instant'});
    await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
    const after=measure();
    const table=document.querySelector('#beta-rounds-table-host table');
    const cells=table?[...table.querySelectorAll('thead tr:first-child th,tbody tr:first-child td')].slice(0,18)
      .map(node=>({text:node.textContent.trim(),rect:rect(node)})):[];
    return {viewport:{width:innerWidth,height:innerHeight,dpr:devicePixelRatio,scrollX,scrollY},before,after,matrixCells:cells};
  });
}
module.exports={normalizeHorizontalScroll};
