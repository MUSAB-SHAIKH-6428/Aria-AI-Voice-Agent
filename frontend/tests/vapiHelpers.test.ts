import assert from 'node:assert/strict'
import test from 'node:test'
import {
  DEFAULT_MANAGER_SETTINGS,
  areManagerSettingsEqual,
  buildAssistantOverrides,
  buildLiveUpdateMessage,
  extractVapiErrorMessage,
  mapLanguageToDeepgram,
  normalizeManagerSettings,
} from '../src/vapiHelpers.ts'

test('normalizeManagerSettings clamps speed and normalizes legacy/invalid values', () => {
  const normalized = normalizeManagerSettings({
    speed: 1.9,
    tone: 'Invalid',
    voice: 'Female voice 2',
    language: 'Hinglish',
    reply_length: 'Detailed',
    custom_instructions: '  Offer 10% off  ',
  })
  assert.equal(normalized.speed, 1.3)
  assert.equal(normalized.tone, 'Friendly')
  assert.equal(normalized.voice, 'shimmer')
  assert.equal(normalized.language, 'Hinglish')
  assert.equal(normalized.reply_length, 'Detailed')
  assert.equal(normalized.custom_instructions, '  Offer 10% off  ')
})

test('buildAssistantOverrides produces Vapi-compatible voice, transcriber, metadata, and variables', () => {
  const overrides = buildAssistantOverrides('call-123', {
    ...DEFAULT_MANAGER_SETTINGS,
    speed: 1.2,
    voice: 'alloy',
    tone: 'Formal',
    language: 'Hindi',
    reply_length: 'Detailed',
    custom_instructions: 'Mention free shipping above 499',
  })

  assert.deepEqual(overrides.voice, {
    provider: 'openai',
    voiceId: 'alloy',
    speed: 1.2,
  })
  assert.deepEqual(overrides.transcriber, {
    provider: 'deepgram',
    model: 'nova-2',
    language: 'hi',
  })
  assert.deepEqual(overrides.metadata, { internal_call_id: 'call-123' })
  const vars = overrides.variableValues as Record<string, string>
  assert.equal(vars.preferred_tone, 'Formal')
  assert.equal(vars.preferred_language, 'Hindi')
  assert.equal(vars.preferred_reply_length, 'Detailed')
  assert.equal(vars.speaking_speed, '1.2')
  assert.equal(vars.custom_instructions, 'Mention free shipping above 499')
  assert.match(vars.behavior_instructions, /MANDATORY POLICY PRECEDENCE/)
  assert.match(vars.behavior_instructions, /Mention free shipping above 499/)
})

test('mapLanguageToDeepgram maps Auto-detect and Hinglish to multi', () => {
  assert.equal(mapLanguageToDeepgram('Auto-detect'), 'multi')
  assert.equal(mapLanguageToDeepgram('Hinglish'), 'multi')
  assert.equal(mapLanguageToDeepgram('English'), 'en')
  assert.equal(mapLanguageToDeepgram('Hindi'), 'hi')
})

test('buildLiveUpdateMessage sends non-triggering system message with policy precedence', () => {
  const msg = buildLiveUpdateMessage({
    ...DEFAULT_MANAGER_SETTINGS,
    tone: 'Empathetic',
    custom_instructions: 'Test instruction',
  })
  assert.equal(msg.type, 'add-message')
  assert.equal(msg.triggerResponseEnabled, false)
  assert.equal(msg.message.role, 'system')
  assert.match(msg.message.content, /MANDATORY POLICY PRECEDENCE/)
  assert.match(msg.message.content, /Empathetic/)
  assert.match(msg.message.content, /Test instruction/)
})

test('extractVapiErrorMessage preserves HTTP status and stage for 400 errors', () => {
  const msg = extractVapiErrorMessage({
    type: 'start-method-error',
    stage: 'web-call-creation',
    error: {
      statusCode: 400,
      message: ['voice.speed must not be greater than 4'],
    },
  })
  assert.equal(msg, 'Vapi HTTP 400 (web-call-creation): voice.speed must not be greater than 4')
})

test('areManagerSettingsEqual detects unsaved changes accurately', () => {
  const a = { ...DEFAULT_MANAGER_SETTINGS }
  const b = { ...DEFAULT_MANAGER_SETTINGS, tone: 'Formal' as const }
  assert.equal(areManagerSettingsEqual(a, { ...DEFAULT_MANAGER_SETTINGS }), true)
  assert.equal(areManagerSettingsEqual(a, b), false)
})
