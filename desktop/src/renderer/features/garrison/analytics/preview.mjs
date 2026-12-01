// Only used by the explicit Timeline preview mode.
export const exampleReport = {
  players: {1:'本席示例',2:'队友示例 A',3:'队友示例 B',4:'队友示例 C'},
  capture: {round:14,self:1,boss_rounds:[14,15],packets:480,messages:130,parse_errors:0,tcp_errors:0,tcp_gaps:0,tcp_midstream:false,
    unknown_messages:{'事件 01':2},parse_error_details:[],tcp_gap_details:[]},
  rounds: {
    8: {phase:'assist',leaks_status:'reported',leaks:{1:0,2:2,3:0,4:0},hp_costs:{1:0,2:1,3:0,4:0},
      assists_status:'reported',assists_others:{1:2,2:0,3:0,4:0},assists:{1:2,2:0,3:0,4:0},unattributed_assists:0,
      assist_pairs:[{killer:1,owner:2,count:2}],
      wave_power:{confirmed_players:[1,2,3,4],rows:[
        {player:2,action:1,planned:8,leaked:2,power:12050,unpriced:0,enemies:[{name:'样例敌人',id:'example_enemy',planned:8,leaked:2,unit_power:6025}]},
        {player:1,action:1,planned:7,leaked:0,power:0,unpriced:0,enemies:[{name:'样例敌人',id:'example_enemy',planned:7,leaked:0,unit_power:6025}]},
      ]}},
    14: {phase:'settle',boss_status:'settlement',boss_ended:true,boss_hp:120000,
      boss_settlement:{1:40000,2:62000,3:0,4:18000},boss_damage:{1:40000,2:62000,3:0,4:18000},
      boss_percent:{1:33,2:51,3:0,4:15},boss_uplink:{1:35000},
      boss_official:[{player:2,identifier:17,damage:58000}],boss_uplink_rows:[{player:1,attacker:89,source:1,damage:35000}]},
  },
};
