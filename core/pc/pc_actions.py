"""Read PC action inputs and pass them through the shared phase projectors."""

import math
import struct

from core.emulator.character_status.character_reader import CharacterInfo, CharacterReader
from core.emulator.enemy_health.enemy_reader import EnemyInfo, EnemyReader, spine_track_remaining
from core.emulator.enemy_health import game_structs as gs
from core.emulator.stage_global_state.memory import ReadFailure


ACTION_FIELDS = ('action_phase', 'remaining_time', 'next_action')


class PcActions:
    def __init__(self, memory, fields):
        self.memory = memory
        self.fields = fields
        self.enemy = EnemyReader(mc=memory)
        self.character = CharacterReader(self.enemy)

    def read(self, entity, domain, machine, values, policy, clock, delta):
        action = dict(values.get('action') or {})
        state_id = action.get('state_id')
        state_enum = gs.EnemyState if domain == 'enemy' else gs.CharacterState
        if not isinstance(state_id, int):
            return {}, set()
        m = self.memory
        phase_on = policy.enabled(domain + '.action_phase')
        time_on = policy.enabled(domain + '.remaining_time')
        next_on = policy.enabled(domain + '.next_action')
        terminal = (gs.EnemyState.TERMINAL, gs.EnemyState.DEAD, gs.EnemyState.REACH_EXIT) if domain == 'enemy' else (
            gs.CharacterState.TERMINAL, gs.CharacterState.DEAD)
        spine = None
        if state_id not in terminal:
            try:
                spine = self._animation(entity, domain, time_on, next_on)
                action.update(spine)
            except (ValueError, ReadFailure):
                pass
        states = {state_enum.BORN: 'BornState', state_enum.REBORN: 'RebornState'}
        if domain == 'character':
            states.update({gs.CharacterState.ATTACK: 'AttackState', gs.CharacterState.COMBAT: 'CombatState',
                           gs.CharacterState.SKILL: 'SkillState'})
        if time_on and state_id in states:
            try:
                node = m.pointer(machine + 0x50)
                m.expect(node, states[state_id])
                state_time = m.unpack(node + 0x18, '<q')[0] / 2**32
                if 0 <= state_time < 86400 and node == m.pointer(machine + 0x50):
                    action['state_time'] = state_time
            except ValueError:
                pass

        can_project = phase_on
        if domain == 'enemy':
            if state_id in (state_enum.ATTACK, state_enum.COMBAT, state_enum.MOVE):
                try:
                    action.update(self._enemy_ability(entity, state_id, time_on))
                except (ValueError, ReadFailure):
                    can_project = state_id == state_enum.MOVE and 'skills' in values
            info = EnemyInfo(entity)
            info.state_id = state_id
            info.action = action
            info.abnormal_combos = values.get('abnormalCombos', [])
            info.abnormal_flags = values.get('abnormalFlags', [])
            info.skills = [(row['name'], row['remaining'], row['period']) for row in values.get('skills', ())]
            info.skills_detail = values.get('skills', [])
            # The projectors consume only the current input. The Android policy
            # setter also performs handset-specific cache management.
            self.enemy._capture_policy = policy
            projected = self.enemy._finalize_enemy_action(info, clock.game_time, clock.frame, frame_duration=delta) if can_project else action
        else:
            if state_id in (state_enum.ATTACK, state_enum.COMBAT, state_enum.IDLE):
                try:
                    action.update(self._unit_abilities(entity))
                except (ValueError, ReadFailure):
                    can_project = state_id == state_enum.IDLE and bool((values.get('skill') or {}).get('ready'))
            if state_id == state_enum.SKILL and 'skill' not in values:
                can_project = False
            info = CharacterInfo(addr=entity, state_id=state_id, action=action, skill=values.get('skill', {}))
            self.character.set_capture_policy(policy)
            self.enemy._scheduler_time_snap = clock.game_time
            self.enemy._fixed_frame_snap = clock.frame
            self.enemy._frame_duration_snap = delta
            projected = self.character._finalize_character_action(info) if can_project else action

        usable = set()
        if can_project and projected.get('phase'):
            usable.add('action_phase')
            if time_on and projected.get('remaining_kind'):
                usable.add('remaining_time')
        if delta is None and state_id not in terminal:
            projected.pop('remaining_frames', None)
        if next_on:
            if domain == 'character' and (state_id in terminal or spine is not None):
                self.character._predict_character_next_action(info, projected)
            elif domain == 'enemy':
                inputs = state_id in terminal or bool(action.get('animation_next_track_name'))
                if ('skills' in values and info.abnormal_flags and info.abnormal_combos
                        and all('family_mask' in row for row in info.skills_detail)):
                    try:
                        projected.update(self._enemy_selection(entity))
                        inputs = True
                    except (ValueError, ReadFailure):
                        pass
                if inputs:
                    self.enemy._skill_names = {row['skill_addr']: row['name'] for row in info.skills_detail
                                               if 'skill_addr' in row}
                    self.enemy._predict_enemy_next_action(info, projected)
            if projected.get('next_action'):
                usable.add('next_action')
        # Character and enemy state machines may switch during a visual update.
        if m.unpack(machine + 0x48, '<i')[0] != state_id:
            raise ReadFailure('inconsistent_capture')
        return projected, usable

    def _enemy_selection(self, entity):
        m = self.memory
        mode = m.pointer(entity + 0x210)
        if mode:
            m.expect_derived(mode, 'UnitMode')
        fields = self.fields('EnemyFields', entity, M_BLOCKER='u64', COMBAT_WRAPPER='u64')
        blocker, wrapper = fields['M_BLOCKER'], fields['COMBAT_WRAPPER']
        if blocker:
            m.expect_derived(blocker, 'Entity')
        result = {'current_mode_addr': mode, 'blocker_addr': blocker}
        if wrapper:
            m.expect(wrapper, 'CombatWrapper')
            owner, ability, skill, picked = m.unpack(wrapper + 0x10, '<3QB')
            if owner != entity or picked not in (0, 1):
                raise ReadFailure('binding_invalid')
            if picked:
                self._ability(entity, ability)
                if not ability:
                    raise ReadFailure('binding_invalid')
            result.update(combat_ability_picked=bool(picked), combat_wrapper_ability_addr=ability,
                          combat_skill_addr=skill)
        return result

    def _ability(self, entity, address):
        if not address:
            return {}
        m = self.memory
        m.expect_derived(address, 'Ability')
        data = self.fields('AbilityFields', address, OWNER='u64', IS_CASTING='u8', CAST_START_FRAME='u32', COOLDOWN_TIMER='u64')
        if data['OWNER'] != entity or data['IS_CASTING'] not in (0, 1):
            raise ReadFailure('binding_invalid')
        result = {'casting': bool(data['IS_CASTING']), 'cast_start_frame': data['CAST_START_FRAME']}
        timer = data['COOLDOWN_TIMER']
        if timer:
            m.expect(timer, 'PeriodicTimer')
            result['cd_remaining'] = self.fields('PeriodicTimerFields', timer, M_REMAINING_TIME='i64')['M_REMAINING_TIME'] / 2**32
        return result

    def _unit_abilities(self, entity):
        m = self.memory
        mode, attack, combat = m.unpack(entity + 0x210, '<QQ8xQ')
        if mode:
            m.expect_derived(mode, 'UnitMode')
            mode_combat, mode_attack = m.unpack(mode + 0x38, '<QQ')
            combat, attack = combat or mode_combat, attack or mode_attack
        return {'attack': self._ability(entity, attack), 'combat': self._ability(entity, combat)}

    def _enemy_ability(self, entity, state_id, with_timing):
        m = self.memory
        if state_id == gs.EnemyState.MOVE:
            base = self._unit_abilities(entity)
            return {'combat_base': base['combat'], 'attack_base': base['attack']}
        attack = state_id == gs.EnemyState.ATTACK
        field = 'ATTACK_WRAPPER' if attack else 'COMBAT_WRAPPER'
        ptr = self.fields('EnemyFields', entity, **{field: 'u64'})[field]
        klass, owner, combat, attack_pointer, fallback = m.unpack(ptr, '<Q8xQQ8xQQ')
        if (m.klass_name(klass) != ('AttackWrapper' if attack else 'CombatWrapper') or owner != entity):
            raise ReadFailure('binding_invalid')
        ability = (attack_pointer if attack else combat) or fallback
        result = self._ability(entity, ability)
        if not attack:
            interrupted = (attack_pointer >> 8) & 0xFF  # CombatWrapper.interrupted at +0x29.
            if interrupted not in (0, 1):
                raise ReadFailure('binding_invalid')
            result['combat_interrupted'] = bool(interrupted)
            if with_timing:
                timer = self.fields('EnemyFields', entity, COMBAT_NEXT_ESCAPE_TIME='i64')['COMBAT_NEXT_ESCAPE_TIME']
                result['combat_escape_time'] = timer / 2**32
        return result

    def _skeleton(self, animator, kind):
        m = self.memory
        if kind == 'SingleSpineAnimator':
            return m.pointer(animator + 0xF0)
        if kind == 'CharacterAnimator':
            face = m.pointer(animator + 0x148)
            m.expect(face, 'FaceConfiguration')
        elif kind == 'MultiSpineAnimator':
            faces, index = m.unpack(animator + 0xF0, '<Q8xi')
            rows = m.list_records(faces, '<Q', 32)
            if not 0 <= index < len(rows):
                raise ReadFailure('binding_invalid')
            face = rows[index][0]
            m.expect(face, 'SubSpineConfig')
        else:
            raise ReadFailure('unsupported_layout')
        return m.pointer(face + 0x10)

    def _animation_name(self, animation):
        m = self.memory
        klass, name = m.unpack(animation, '<Q8xQ')
        if m.klass_name(klass) != 'Animation':
            raise ReadFailure('binding_invalid')
        return m.read_ustring(name)

    def _animation(self, entity, domain, with_timing, with_next):
        m = self.memory
        slot = entity + (0x468 if domain == 'character' else 0x1A0)
        animator = m.pointer(slot)
        kind = m.read_klass_name(animator)
        skeleton = self._skeleton(animator, kind)
        m.expect_derived(skeleton, 'SkeletonAnimation')
        skeleton_fields, state_fields = gs.SkeletonAnimationFields, gs.SpineAnimationStateFields
        state, skeleton_speed = m.unpack(skeleton + skeleton_fields.STATE,
            f'<Q{skeleton_fields.TIME_SCALE - skeleton_fields.STATE - 8}xf')
        state_data = m.unpack(state, f'<{state_fields.TIME_SCALE + 4}s')[0]
        if m.klass_name(struct.unpack_from('<Q', state_data)[0]) != 'AnimationState':
            raise ReadFailure('binding_invalid')
        tracks = struct.unpack_from('<Q', state_data, state_fields.TRACKS)[0]
        state_speed = struct.unpack_from('<f', state_data, state_fields.TIME_SCALE)[0]
        track_list_class, items, count = m.unpack(tracks, '<Q8xQi')
        if m.klass_name(track_list_class) != 'ExposedList`1' or not 0 < count <= 16:
            raise ReadFailure('binding_invalid')
        capacity, track = m.unpack(items + 0x18, '<QQ')
        if count > capacity:
            raise ReadFailure('binding_invalid')
        raw = m.read(track, gs.SpineTrackEntryFields.READ_SIZE)
        fields = gs.SpineTrackEntryFields
        if (raw is None or m.klass_name(struct.unpack_from('<Q', raw)[0]) != 'TrackEntry'
                or raw[fields.LOOP] not in (0, 1) or struct.unpack_from('<i', raw, 0x60)[0] != 0):
            raise ReadFailure('binding_invalid')
        start, end, elapsed, speed = [struct.unpack_from('<f', raw, offset)[0] for offset in (
            fields.ANIMATION_START, fields.ANIMATION_END, fields.TRACK_TIME, fields.TIME_SCALE)]
        key, animator_speed = m.unpack(animator + 0xD8, '<Qf')
        if not all(math.isfinite(value) for value in (start, end, elapsed, speed, skeleton_speed, state_speed, animator_speed)):
            raise ReadFailure('binding_invalid')
        animation = struct.unpack_from('<Q', raw, fields.ANIMATION)[0]
        result = {'animation_track_name': self._animation_name(animation), 'animation_track_time': elapsed,
                  'animation_track_speed': speed * skeleton_speed * state_speed, 'animation_exact': True,
                  'animation_loop': bool(raw[fields.LOOP]), 'animation_key': m.read_ustring(key),
                  'animation_speed': animator_speed}
        if with_timing:
            result['animation_remaining'] = spine_track_remaining(start, end, elapsed, speed, state_speed,
                                                                  skeleton_speed, result['animation_loop'])
        if with_next:
            queued = struct.unpack_from('<Q', raw, fields.NEXT)[0]
            if queued:
                queued_class, queued_animation = m.unpack(queued, '<Q8xQ')
                if m.klass_name(queued_class) != 'TrackEntry':
                    raise ReadFailure('binding_invalid')
                result['animation_next_track_name'] = self._animation_name(queued_animation)
        requests = [(slot, 8), (skeleton + skeleton_fields.STATE, 8), (state + state_fields.TRACKS, 8),
                    (tracks + 0x10, 12), (items + 0x20, 8)]
        expected = [struct.pack('<Q', animator), struct.pack('<Q', state), struct.pack('<Q', tracks),
                    struct.pack('<Qi', items, count), struct.pack('<Q', track)]
        if m.batch_read(requests) != expected or self._skeleton(animator, kind) != skeleton:
            raise ReadFailure('inconsistent_capture')
        return result
