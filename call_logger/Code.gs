/**
 * Rednour call logger — receives clicks from the "Rednour Lead Bot" Slack cards.
 * Caller types the number he called, picks what happened, and the call is logged
 * on the card (same as the lis pendens cards). HOT / appointment outcomes ping Garrett.
 *
 * Setup: Project Settings → Script properties → add SLACK_BOT_TOKEN (the xoxb- bot token).
 * Deploy → Web app → Execute as: Me, Who has access: Anyone. Put the web app URL in the
 * Slack app's Interactivity "Request URL".
 */
var TEAM_ID = 'T0AU7U6FP0D';
var GARRETT = 'U0CJFN636V6';
var HOT = ['Interested – HOT', 'Appointment Set', 'Callback Requested'];

function doPost(e) {
  try {
    var payload = JSON.parse(e.parameter.payload);
    if (!payload.team || payload.team.id !== TEAM_ID) return ok_();
    if (payload.type !== 'block_actions') return ok_();
    var action = payload.actions[0];
    if (action.action_id !== 'log_outcome') return ok_();

    var outcome = action.selected_option.value;
    var number = findNumber_(payload.state && payload.state.values);
    var who = (payload.user && (payload.user.name || payload.user.username)) || 'caller';
    var time = Utilities.formatDate(new Date(), 'America/New_York', 'h:mm a');
    var line;
    if (!number) {
      line = ':x: ' + who + ' · ' + time + ' · picked *' + outcome +
             '* with no 10-digit number in the box — NOT logged. Type the number you called, then pick again.';
    } else {
      var pretty = '(' + number.substr(0, 3) + ') ' + number.substr(3, 3) + '-' + number.substr(6);
      line = ':white_check_mark: ' + who + ' · ' + time + ' · <tel:+1' + number + '|' + pretty + '> → *' + outcome + '*';
    }

    var msg = payload.message;
    var blocks = rebuild_(msg.blocks, line);
    slack_('chat.update', {channel: payload.channel.id, ts: msg.ts, blocks: JSON.stringify(blocks),
                           text: msg.text || 'Lead card'});
    if (number && HOT.indexOf(outcome) >= 0) {
      slack_('chat.postMessage', {channel: payload.channel.id, thread_ts: msg.ts,
        text: ':fire: <@' + GARRETT + '> ' + outcome + ' — ' + who + ' just logged ' + line.replace(/^:white_check_mark: /, '')});
    }
  } catch (err) {
    console.error(err);
  }
  return ok_();
}

function findNumber_(values) {
  if (!values) return '';
  for (var b in values) {
    for (var a in values[b]) {
      var v = values[b][a].value;
      if (v) {
        var digits = String(v).replace(/\D/g, '');
        if (digits.length === 11 && digits.charAt(0) === '1') digits = digits.substr(1);
        if (digits.length === 10) return digits;
      }
    }
  }
  return '';
}

/** Keep the card, append the log line, and give the number box a fresh id so it clears. */
function rebuild_(blocks, line) {
  var out = [];
  var log = null;
  for (var i = 0; i < blocks.length; i++) {
    var b = blocks[i];
    if (b.block_id === 'call_log') { log = b; continue; }
    if (b.type === 'input' || b.block_id === 'log_controls') continue;
    out.push(b);
  }
  var lines = log ? log.text.text + '\n' + line : line;
  out.push(controls_(new Date().getTime()));
  out.push(outcomes_());
  out.push({type: 'section', block_id: 'call_log', text: {type: 'mrkdwn', text: lines}});
  return out;
}

function controls_(suffix) {
  return {
    type: 'input', block_id: 'num_' + suffix, dispatch_action: false, optional: true,
    label: {type: 'plain_text', text: 'Number you called'},
    element: {type: 'plain_text_input', action_id: 'number',
              placeholder: {type: 'plain_text', text: '(502) 555-1234'}},
    hint: {type: 'plain_text', text: 'Type the number, then pick what happened below.'}
  };
}

var OUTCOMES = ['No Answer', 'Voicemail', 'Wrong Number', 'Disconnected', 'DNC Correct', 'Not Interested',
                'Callback Requested', 'Interested – HOT', 'Appointment Set', 'Already Sold / Listed'];

function outcomes_() {
  return {
    type: 'actions', block_id: 'log_controls',
    elements: [{type: 'static_select', action_id: 'log_outcome',
                placeholder: {type: 'plain_text', text: 'Pick what happened'},
                options: OUTCOMES.map(function (o) {
                  return {text: {type: 'plain_text', text: o}, value: o};
                })}]
  };
}

function slack_(method, params) {
  var token = PropertiesService.getScriptProperties().getProperty('SLACK_BOT_TOKEN');
  var res = UrlFetchApp.fetch('https://slack.com/api/' + method, {
    method: 'post', payload: params, headers: {Authorization: 'Bearer ' + token}, muteHttpExceptions: true
  });
  var data = JSON.parse(res.getContentText());
  if (!data.ok) console.error(method + ': ' + data.error);
  return data;
}

function ok_() {
  return ContentService.createTextOutput('');
}
