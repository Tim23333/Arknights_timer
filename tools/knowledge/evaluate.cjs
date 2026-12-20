/* Request-local evaluator. No persistent account state. */
(function () {
  'use strict';

  function check(test, message) {
    if (!test) throw new Error(message);
  }

  // Text input is one-based for potential and skill slot. Timer JSON is zero-based.
  function parseInput(text) {
    const input = text.replace(/^\uFEFF/, '').trim();
    check(input, '请提供本次可用的干员。');
    if (input.startsWith('{') || input.startsWith('[')) {
      let data;
      try { data = JSON.parse(input); } catch { throw new Error('练度 JSON 格式错误。'); }
      const list = Array.isArray(data) ? data : data.squad ?? data.data?.squad ?? data.operators;
      check(Array.isArray(list) && list.length, '需要非空的干员数组、squad 或 operators。');
      return list;
    }
    return input.split(/\r?\n/).filter(line => line.trim()).map((line, i) => {
      const [charName, ...fields] = line.trim().split(/[\s,，]+/);
      check([2,3,5,6].includes(fields.length) && fields.every(v => /^\d+$/.test(v)),
            '第 '+(i+1)+' 行请按格式填写。技能序号与技能等级需一同提供。');
      const [phase,level,potential,slot,skillLvl,cost] = fields.map(Number);
      return {charName,phase,level,potentialRank:potential == null ? null : potential-1,
              skillIndex:slot == null ? null : slot-1,skillLvl,cost};
    });
  }

  const integer = (n,lo,hi) => Number.isInteger(n) && n >= lo && n <= hi;
  function resolveUnit(raw, operators) {
    check(raw && typeof raw === 'object', '干员记录格式错误。');
    check(raw.charId==null || typeof raw.charId==='string', 'charId 应为字符串。');
    const id = raw.charId?.split('@')[0];
    const matches = Object.keys(operators).filter(k => id ? k === id :
      k === raw.charName || operators[k].name === raw.charName);
    check(matches.length === 1, '未能唯一识别干员，请核对名称或填写 charId。');
    const key = matches[0], unit = operators[key], name = unit.name;
    const {phase, level, potentialRank:rank, skillLvl} = raw;
    const state = unit.phases[phase];
    check(integer(phase,0,unit.phases.length-1) && integer(level,1,state.max), name+' 的精英阶段或等级不符合角色上限。');
    check(rank == null || integer(rank,0,5), name+' 的潜能超出范围。');
    check(raw.cost == null || integer(raw.cost,0,999), name+' 的实际费用无效。');
    const frames = state.frames;
    function stat(field) {
      const lo=frames[0], hi=frames[frames.length-1];
      if (!Number.isFinite(lo?.[field]) || !Number.isFinite(hi?.[field])) return null;
      const t=(level-lo.level)/Math.max(1,hi.level-lo.level);
      return Math.round(lo[field]+t*(hi[field]-lo[field]));
    }
    const base = stat('cost');
    const cost = raw.cost ?? (base == null ? null :
      Math.max(0,base-unit.discounts.slice(0,rank ?? 0).reduce((a,b)=>a+b,0)));
    const costSource = raw.cost != null ? '提供值' : rank == null ? '基础，潜能未知' : '表估';
    let slot = raw.skillIndex;
    if (raw.skillId) {
      const pos = unit.skills.findIndex(sk => sk.id === raw.skillId);
      check(pos >= 0 && (slot == null || slot === pos), name+' 的技能 ID 与技能槽不一致。');
      slot = pos;
    }
    let skill = null;
    if (slot != null || skillLvl != null) {
      const choices=unit.skills[slot]?.levels;
      check(integer(slot,0,unit.skills.length-1) && integer(skillLvl,1,choices.length),
            name+' 的技能与等级不匹配。');
      const tier=choices[skillLvl-1];
      const unlocked=tier.requires.every(gate => phase > (gate.phase ?? 0) ||
        (phase === (gate.phase ?? 0) && level >= (gate.level ?? 1)));
      check(unlocked && (skillLvl<=7 || phase===2) && (skillLvl<=4 || phase>=1),
            name+' 尚未解锁该技能或技能等级。');
      const {requires,...details}=tier;
      skill={...details,slot:slot+1,level:skillLvl,id:unit.skills[slot].id};
    }
    let moduleName = null;
    if (raw.uniequipId || raw.uniequipLevel != null) {
      check(Object.hasOwn(unit.modules,raw.uniequipId) && integer(raw.uniequipLevel,1,3),
            name+' 的模组 ID 或等级不符合目录。');
      moduleName=unit.modules[raw.uniequipId]+' Lv.'+raw.uniequipLevel;
    }
    const {branch,profession,position,tags}=unit;
    const block=stat('blockCnt');
    const roles=[];
    if (position===1 && block>0 && [512,1,4].includes(profession) &&
        !['bearer','tactician','summoner','merchant'].includes(branch)) roles.push('拦截');
    if (branch==='fastshot') roles.push('对空');
    if (profession===8 && !['incantationmedic'].includes(branch)) roles.push('治疗');
    if (['corecaster','funnel','splashcaster','chain','mystic','soulcaster','artsfghter'].includes(branch))
      roles.push('法伤');
    if (tags.includes('群攻') || ['splashcaster','chain','aoesniper','centurion'].includes(branch))
      roles.push('清群');
    if (position===2 && [2,32].includes(profession) && !['phalanx'].includes(branch)) roles.push('火力');
    if (skill && /(?:获得|回复|恢复|增加).*?部署费用/.test(skill.effect) && profession===512) roles.push('回费');
    return {id:key,name,phase,level,potential:rank==null?null:rank+1,skill,branch,moduleName,
            cost,costSource,block,roles,hp:stat('maxHp'),attack:stat('atk'),defense:stat('def'),
            support:raw.isAssistChar===true};
  }

  function describe(u) {
    const skill=u.skill?' S'+u.skill.slot+' Lv.'+u.skill.level:' 技能未知';
    return u.name+'（精'+u.phase+' Lv.'+u.level+skill+'，'+(u.cost??'?')+' 费·'+u.costSource+
      (u.moduleName?'，'+u.moduleName:'')+'）';
  }

  function analyze(stage, db, roster, {allowSupport=false}={}) {
    check(stage?.kind==='stage' && db.stages[stage.id], '需要有效的关卡 ID。');
    const env=db.stages[stage.id];
    const units=[], excluded=[], seen=new Set();
    for (const item of roster) {
      for (const flag of ['isAssistChar','available','owned']) {
        check(item?.[flag]===undefined || typeof item[flag]==='boolean',flag+' 必须为布尔值。');
      }
      if (item?.available===false || item?.owned===false && item?.isAssistChar!==true) {
        excluded.push('不可用'); continue;
      }
      if (item?.isAssistChar===true && !allowSupport) { excluded.push('助战'); continue; }
      const unit=resolveUnit(item,db.operators);
      check(!seen.has(unit.id),unit.name+' 重复，请只保留本次使用的技能配置。');
      seen.add(unit.id);
      units.push(unit);
    }
    check(units.length,'本次没有可用干员。');
    check(units.filter(u=>u.support).length<=1,'一次只能选择一名助战。');
    const needs=[],warnings=[],steps=[],picks=[];
    const result={schema:'ark-plan/v1',stageId:stage.id,version:db.version,
                  units,excluded,needs,warnings,steps,picks,environment:env};
    if (!stage.hasLevel || !stage.enemyIds.length || !Number.isFinite(env.initial)) {
      warnings.push('缺少可核对的关卡结构、敌人或初始费用，仅展示练度，不推算部署顺序。');
      return result;
    }
    if (stage.mapStatus!=='双源格位一致') warnings.push('地图未通过双源核对，以下只给岗位，不给格号。');
    if (stage.difficulty!==1) warnings.push('核对附加条件和禁用职业，基础费用与部署上限可能被覆盖。');
    if (env.goals>1) warnings.push('有多个保护目标，分路线复核阻挡与治疗，不能用单个守点代表所有防线。');
    if (units.some(u=>!u.skill)) warnings.push('有干员未提供技能，未计入其主动技能收益。');
    if (units.some(u=>u.support)) warnings.push('包含本次明确允许的助战，请核实助战技能是否可用。');
    const chosen = new Set();
    function assign(role,reason,score) {
      needs.push({role,reason});
      const options=units.filter(u=>u.roles.includes(role)).sort((a,b)=>score(b)-score(a)||a.id.localeCompare(b.id));
      if (!options.length) {
        warnings.push('缺少已核实的'+role+'人选。'+reason);
        return null;
      }
      const best=options[0];
      picks.push({role,reason,id:best.id,alternative:options[1]?.id??null,shared:chosen.has(best.id)});
      chosen.add(best.id);
      return best;
    }
    const trained=u=>u.phase*12+u.level/5+(u.skill?.level??0)*2;
    const damage=u=>(u.attack??0)/10+trained(u)-(u.cost??40);
    // Compare nominal first-cycle windows, never treat SP as elapsed battle time.
    const economy=u=>trained(u)/3-(u.cost??40)*2-(u.skill.cost??30)+(u.skill.initial??0)
      -(u.skill.duration>0?u.skill.duration:0)+(chosen.has(u.id)?8:0);
    const initial=env.initial;
    if (env.ground) {
      const first=assign('拦截','第一批地面敌人抵达前要有可靠阻挡。',u=>
        (u.cost==null?-200:u.cost<=initial?200:0)+Math.min(2,u.block)*12+
        (u.branch==='pioneer'?10:0)+trained(u)+(u.defense??0)/30-(u.cost??40)*4);
      if (first) {
        const gap=first.cost==null?null:Math.max(0,first.cost-initial);
        steps.push('首挡用'+describe(first)+'，基础挡'+first.block+'。'+
          (gap==null?'先确认卡费。':gap?'相对初始费还差 '+gap+' 费，等卡片可用，若赶不上接敌需补低费首挡。':'按初始费用可优先考虑，先看局内卡费。'));
        if (first.block===1 && env.crowd) warnings.push('首挡只能挡一，连续来敌前补阻挡或提前清群。');
      }
      for (const [goal,cells] of Object.entries(env.chokes))
        steps.push('通往 '+goal+' 的共同地面检查点为 '+cells.join('、')+'，确认可部署并留后备阻挡。');
    }
    if (env.air.length) {
      const anti=assign('对空','优先检查 '+env.air.slice(0,3).join('、')+' 的航线。',damage);
      if (anti) steps.push('空中目标经过前部署'+describe(anti)+'，'+
          (env.terrain.includes('tile_gazebo')?'优先比较防空符文与普通高台的覆盖。':'检查射程是否覆盖漏点。'));
      else warnings.push('未发现速射手。其他职业也可能对空，需要按技能、射程和优先级单独复核。');
    }
    if (env.ground && (units.some(u=>u.roles.includes('回费')) || /费用.*减|减.*费用/.test(env.description))) {
      const dp=assign('回费','优先确认首轮技力与费用到账方式。',economy);
      if (dp) steps.push('由'+describe(dp)+'回费。'+
        (dp.branch==='bearer'?'等后方阻挡到位再执旗，技能期间阻挡为零。':'')+
        '观察实际到账再换人。');
    }
    const fire=assign('火力','需要可持续的远程输出。',u=>damage(u)-2*(u.cost??40));
    if (fire && !steps.some(s=>s.includes(describe(fire))))
      steps.push('费用允许时让'+describe(fire)+'覆盖拦截位置，先处理积压的敌人。');
    if (env.crowd) {
      const wave=assign('清群','主波次含成组出敌，检查交火区和阻挡压力。',damage);
      if (wave && wave !== fire) steps.push('成组来敌前让'+describe(wave)+'覆盖主交火区。');
      if (wave && wave === fire) steps.push(wave.name+'兼顾清群，成组来敌前留好技能或补阻挡。');
    }
    if (env.armor && (!fire?.attack || env.armor.defense>=fire.attack*0.6)) {
      const arts=assign('法伤','参考敌人 '+env.armor.name+' 的表内防御为 '+env.armor.defense+'，同时核对法抗。',damage);
      if (arts && arts!==fire && !steps.some(s=>s.includes(describe(arts))))
        steps.push('若物理清场吃力，考虑'+describe(arts)+'，先检查目标法抗。');
    }
    const heal=assign('治疗','长时间接敌时复核持续治疗或替代续航。',
      u=>trained(u)+(u.attack??0)/10-(u.cost??40));
    if (heal) steps.push('前排持续掉血前补'+describe(heal)+'，确认其治疗范围和目标限制。');
    if (env.limit && chosen.size>env.limit) warnings.push('候选人数超过同时部署上限，按波次轮换。');
    if (env.terrain.includes('tile_infection')) warnings.push('活性源石同时影响敌我，另留治疗和技能窗口。');
    if (env.description.includes('障碍物')) warnings.push('障碍物会改变路线，放置后重查各路交会点。');
    if (env.description.includes('自然回复速度减半')) warnings.push('自然回费减半，优先保留首挡和换人费用。');
    return result;
  }

  function format(stage, plan) {
    const lines = ['## 本次练度分析 · '+[stage.code,stage.name].filter(Boolean).join(' '),
      '可用 '+plan.units.length+' 人，已排除 '+plan.excluded.length+' 条。只列本次名单内的候选。'];
    const find = id => plan.units.find(u=>u.id===id);
    if (plan.environment.description) lines.push(plan.environment.description);
    if (plan.picks.length) {
      lines.push('基础初始费用 '+plan.environment.initial+'，部署上限 '+(plan.environment.limit??'待核对')+'。');
      lines.push('## 处理顺序');
      plan.steps.forEach((s,i)=>lines.push((i+1)+'. '+s));
      lines.push('## 岗位与可选替补');
      for (const pick of plan.picks) {
        const unit=find(pick.id);
        lines.push('- '+pick.role+'　'+unit.name+(pick.shared?'（兼任）':'')+
          (pick.alternative?'，替补候选 '+describe(find(pick.alternative)):'')+'。'+pick.reason);
      }
      lines.push('## 本次技能');
      for (const id of new Set(plan.picks.map(p=>p.id))) {
        const u=find(id), s=u.skill;
        if (s) lines.push('- '+describe(u)+' · '+s.name+'　'+(s.activation??'触发待核')+
          '，基础技力 '+(s.initial??'—')+'/'+(s.cost??'—')+
          (s.duration>0?'，持续 '+s.duration+' 秒':'')+'。'+s.effect);
      }
    }
    if(plan.warnings.length) lines.push('## 缺口与复核',...plan.warnings.map(w=>'- '+w));
    lines.push('这是条件建议，未模拟伤害或保证通关。表估按精英阶段与已知潜能计算，基础面板按等级插值，信赖、装备、天赋与局内修正不自动叠加。');
    return lines.join('\n\n');
  }

  module.exports={parseInput,analyze,format};
})();
