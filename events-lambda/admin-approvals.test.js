import {beforeEach, test} from 'node:test';
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {generateKeyPairSync, sign} from 'node:crypto';
import {DynamoDBClient} from '@aws-sdk/client-dynamodb';
import {IdentitystoreClient, ResourceNotFoundException} from '@aws-sdk/client-identitystore';
import {SSMClient} from '@aws-sdk/client-ssm';
import {decide, problemWith, request, script} from './admin-approvals.js';

const {publicKey, privateKey} = generateKeyPairSync('ed25519');
const PUBLIC_KEY = publicKey.export({format: 'der', type: 'spki'}).subarray(-32).toString('hex');
const PARAMETERS = {
    '/admin/approvals_discord_app': {bot_token: 'secret', public_key: PUBLIC_KEY, channel_id: '55'},
    '/admin/discord_user_ids': {mattgodbolt: '1', partouf: '2', poweruser: '4', 'no-sign-in': '5'},
};
const CONTEXT = {invokedFunctionArn: 'arn:aws:lambda:us-east-1:123:function:admin-approvals-request:partouf-agent'};

let aws;

// A small stand-in for the table, the sign-in groups, Systems Manager and Discord
beforeEach(t => {
    process.env.IDENTITY_STORE_ID = 'd-1';
    process.env.ADMIN_GROUP_ID = 'group-admin';
    process.env.ADMIN_NODE = 'i-1';
    aws = {
        items: {},
        sent: [],
        discord: [],
        sendError: null,
        discordStatus: 200,
        groupError: null,
        exitCode: 0,
        instance: 'i-1',
    };
    t.mock.method(DynamoDBClient.prototype, 'send', async ({constructor, input}) => {
        if (constructor.name === 'ScanCommand') {
            assert.match(input.FilterExpression, /^#state = :pending AND expires_at BETWEEN :oldest AND :newest AND/);
            const [oldest, newest] = [':oldest', ':newest'].map(name => input.ExpressionAttributeValues[name].N);
            const old = ({state, expires_at: {N: at}}) => state.S === 'pending' && at >= oldest && at <= newest;
            return {Items: Object.values(aws.items).filter(item => old(item) && item.message_id && !item.post)};
        }
        if (constructor.name === 'PutItemCommand') return void (aws.items[input.Item.id.S] = input.Item);
        const item = aws.items[(input.Key ?? {}).id.S];
        if (constructor.name === 'GetItemCommand') return {Item: item};
        const values = input.ExpressionAttributeValues;
        if (input.ConditionExpression) {
            assert.match(input.ConditionExpression, /^#state = :pending( AND expires_at > :now)?$/);
            const late = ':now' in values && Number(item?.expires_at.N) <= Number(values[':now'].N);
            if (item?.state.S !== 'pending' || late)
                throw Object.assign(new Error('no'), {name: 'ConditionalCheckFailedException'});
        }
        for (const [short, name] of Object.entries(input.ExpressionAttributeNames)) {
            assert.ok(input.UpdateExpression.includes(`${short} = :${name}`));
            item[name] = values[`:${name}`];
        }
        return {Attributes: item};
    });
    t.mock.method(IdentitystoreClient.prototype, 'send', async ({constructor, input}) => {
        assert.equal(input.IdentityStoreId, 'd-1');
        if (constructor.name === 'GetUserIdCommand') {
            const name = input.AlternateIdentifier.UniqueAttribute.AttributeValue;
            if (name === 'no-sign-in') throw new ResourceNotFoundException({message: 'no', $metadata: {}});
            return {UserId: `id-${name}`};
        }
        if (aws.groupError) throw aws.groupError;
        assert.deepEqual(input.GroupIds, ['group-admin']);
        return {Results: [{MembershipExists: ['id-mattgodbolt', 'id-partouf'].includes(input.MemberId.UserId)}]};
    });
    t.mock.method(SSMClient.prototype, 'send', async ({constructor, input}) => {
        switch (constructor.name) {
            case 'GetParametersCommand': {
                return {Parameters: input.Names.map(Name => ({Name, Value: JSON.stringify(PARAMETERS[Name])}))};
            }
            case 'SendCommandCommand': {
                aws.sent.push(input);
                if (aws.sendError) throw aws.sendError;
                return {Command: {CommandId: 'cmd-1'}};
            }
            case 'ListCommandsCommand': {
                return {Commands: [{InstanceIds: [aws.instance], Comment: aws.sent[0].Comment}]};
            }
            default: {
                return {ResponseCode: aws.exitCode, StatusDetails: aws.exitCode ? 'Failed' : 'Success'};
            }
        }
    });
    t.mock.method(globalThis, 'fetch', async (url, {method, body}) => {
        aws.discord.push({url, method, ...JSON.parse(body)});
        return {ok: aws.discordStatus === 200, status: aws.discordStatus, json: async () => ({id: '99'})};
    });
});

// Presses the button whose id starts like this, if there is one.
function press(start, {user = '1', key = privateKey} = {}) {
    const buttons = aws.discord.flatMap(({components}) => components ?? []).flatMap(row => row.components);
    const custom_id = buttons.find(button => button.custom_id.startsWith(`${start}:`))?.custom_id ?? start;
    const body = JSON.stringify({
        type: 3,
        channel_id: '55',
        member: {user: {id: user}},
        message: {id: '99'},
        data: {custom_id},
    });
    return signed(body, key);
}

function signed(body, key = privateKey) {
    const headers = {
        'x-signature-timestamp': '1700000000',
        'x-signature-ed25519': sign(null, Buffer.from('1700000000' + body), key).toString('hex'),
    };
    return {headers, body: Buffer.from(body).toString('base64'), isBase64Encoded: true};
}

async function answer(event) {
    const {body} = await decide(event);
    return body;
}

async function status(event) {
    const {statusCode} = await decide(event);
    return statusCode;
}

const secondsAgo = seconds => String(Math.floor(Date.now() / 1000) - seconds);
const ask = (command = 'uptime') => request({command, reason: 'a test', where: 'cloud'}, CONTEXT);

test("a request shows the whole command, pings only the agent's owner and runs nothing", async () => {
    const {id} = await ask("echo 'a  b' @everyone\necho <@2>");
    const [message] = aws.discord;
    assert.equal(message.url, 'https://discord.com/api/v10/channels/55/messages');
    assert.ok(message.content.includes("\n```\necho 'a  b' @everyone\necho <@2>\n```"));
    assert.ok(message.content.startsWith("<@2>'s agent (cloud) asks to run this on the admin node. Reason: `a test`"));
    assert.deepEqual(message.allowed_mentions, {users: ['2']});
    assert.deepEqual(
        message.components[0].components.map(button => button.custom_id.replace(/:[\w-]{43}$/, '')),
        [`approve:${id}`, `deny:${id}`],
    );
    assert.equal(aws.items[id].state.S, 'pending');
    assert.equal(aws.sent.length, 0);
});

test('a reason cannot add lines or end its own quoting', async () => {
    await request({command: 'uptime', reason: 'ok`\n```\nls\n```', where: 'x'}, CONTEXT);
    const [first, ...rest] = aws.discord[0].content.split('\n');
    assert.equal(first.split('`').length, 3);
    assert.deepEqual(rest, ['```', 'uptime', '```']);
});

test('commands that could not be shown exactly are refused', async () => {
    const bad = [
        '',
        ' \n',
        'x'.repeat(1501),
        'a\n'.repeat(30),
        'echo \u202Etxt',
        'a\rb',
        '```',
        '{{x}}',
        undefined,
        ['ls'],
    ];
    for (const command of bad) {
        const {error} = await ask(command ?? null);
        assert.ok(error, String(command));
    }
    assert.equal(aws.discord.length, 0);
    assert.deepEqual(aws.items, {});
    assert.equal(problemWith('x'.repeat(1500)), null);
});

test('the longest request fits in a Discord message', async () => {
    await request({command: 'x'.repeat(1500), reason: 'y'.repeat(5000), where: 'cloud'}, CONTEXT);
    assert.ok(aws.discord[0].content.length <= 1900);
});

test('the buttons of a request that may not have been posted do nothing', async () => {
    aws.discordStatus = 500;
    await assert.rejects(ask(), /HTTP 500/);
    const [id] = Object.keys(aws.items);
    assert.match(await answer(press(`approve:${id}`)), /expired: this did not run/);
    assert.equal(aws.sent.length, 0);
});

test('a request approved before the post seemed to fail still counts', async t => {
    t.mock.method(globalThis, 'fetch', async (url, {body}) => {
        aws.discord.push(JSON.parse(body));
        const [id] = Object.keys(aws.items);
        await answer(press(`approve:${id}`));
        return {ok: false, status: 500};
    });
    const {id} = await ask();
    assert.equal(aws.items[id].state.S, 'approved');
    assert.equal(aws.sent.length, 1);
});

test('only an alias can ask', async () => {
    const context = {invokedFunctionArn: 'arn:aws:lambda:us-east-1:123:function:admin-approvals-request'};
    assert.ok('error' in (await request({command: 'uptime', reason: 'a test'}, context)));
    assert.equal(aws.discord.length, 0);
});

test('approving runs exactly the command that was asked for, once', async () => {
    const {id} = await ask();
    const update = JSON.parse(await answer(press(`approve:${id}`)));
    assert.equal(update.type, 7);
    assert.deepEqual(update.data.components, []);
    assert.ok(update.data.content.includes('approved by <@1>'));
    assert.deepEqual(aws.sent[0].Parameters.commands, [script('uptime')]);
    assert.deepEqual(aws.sent[0].InstanceIds, ['i-1']);
    assert.equal(aws.items[id].command_id.S, 'cmd-1');

    const again = JSON.parse(await answer(press(`approve:${id}`)));
    assert.equal(again.data.flags, 64);
    assert.equal(aws.sent.length, 1);
});

test('nothing runs without a good signature', async () => {
    const {id} = await ask();
    const forged = press(`approve:${id}`, {key: generateKeyPairSync('ed25519').privateKey});
    const changed = {...press(`deny:${id}`), body: press(`approve:${id}`).body};
    const unsigned = {...press(`approve:${id}`), headers: {}};
    const pretending = {...unsigned, body: JSON.stringify({source: 'aws.ssm'}), isBase64Encoded: false};
    for (const event of [forged, changed, unsigned, pretending]) assert.equal(await status(event), 401);
    assert.equal(aws.sent.length, 0);
    assert.equal(aws.items[id].state.S, 'pending');
});

test('nothing runs if someone else presses, or on Deny, or after an hour', async () => {
    const {id} = await ask();
    // Not in the group, no sign-in of their own, and not in the list of Discord ids
    for (const user of ['4', '5', '6']) assert.match(await answer(press(`approve:${id}`, {user})), /can't approve/);
    assert.equal(aws.items[id].state.S, 'pending');
    assert.match(await answer(press(`deny:${id}`)), /did not run/);
    assert.match(await answer(press(`approve:${id}`)), /already decided/);

    const {id: old} = await ask();
    aws.items[old].expires_at.N = String(Math.floor(Date.now() / 1000) - 1);
    const tidied = JSON.parse(await answer(press(`approve:${old}`)));
    assert.equal(tidied.type, 7);
    assert.match(tidied.data.content, /expired: this did not run/);
    assert.deepEqual(tidied.data.components, []);
    assert.match(await answer(press('approve:made-up')), /already decided/);
    assert.equal(aws.sent.length, 0);
});

test("a press does nothing if AWS can't say who is an admin", async () => {
    const {id} = await ask();
    aws.groupError = new Error('AccessDeniedException');
    await assert.rejects(decide(press(`approve:${id}`)), /AccessDenied/);
    assert.equal(aws.items[id].state.S, 'pending');
    assert.equal(aws.sent.length, 0);
});

test('only the command that was shown can run', async t => {
    t.mock.method(console, 'error', () => {});
    const {id} = await ask();
    aws.items[id].command.S = 'ls';
    assert.match(await answer(press(`approve:${id}`)), /MAY NOT HAVE STARTED \(CommandChanged\)/);
    assert.equal(aws.items[id].state.S, 'failed');
    assert.equal(aws.sent.length, 0);
});

test('any admin can approve', async () => {
    const {id} = await ask();
    await decide(press(`approve:${id}`, {user: '2'}));
    assert.equal(aws.items[id].decided_by.S, 'partouf');
    assert.equal(aws.sent.length, 1);
});

test('a command that may not have started says so', async t => {
    t.mock.method(console, 'error', () => {});
    const {id} = await ask();
    aws.sendError = Object.assign(new Error('no'), {name: 'TimeoutError'});
    assert.match(await answer(press(`approve:${id}`)), /MAY NOT HAVE STARTED \(TimeoutError\)/);
    assert.equal(aws.items[id].state.S, 'failed');
});

test('the message says how the command ended', async t => {
    t.mock.method(globalThis, 'setTimeout', callback => callback());
    const end = {source: 'aws.ssm', detail: {'command-id': 'cmd-1', status: 'Failed'}};
    const {id} = await ask();
    await decide(press(`approve:${id}`));
    aws.exitCode = 3;
    aws.instance = 'i-2';
    await decide(end);
    assert.equal(aws.discord.length, 1, 'another instance has nothing to do with this');
    aws.instance = 'i-1';
    aws.items[id].command_id.S = 'cmd-2';
    await decide(end);
    assert.equal(aws.discord.length, 1, 'neither has another command with the same comment');
    delete aws.items[id].command_id;
    aws.items[id].state.S = 'denied';
    await decide(end);
    assert.equal(aws.discord.length, 1, 'nor has any command if it was denied');
    // The start seemed to fail, so its id isn't known.
    aws.items[id].state.S = 'failed';
    await decide(end);
    const edit = aws.discord[1];
    assert.equal(edit.method, 'PATCH');
    assert.deepEqual(edit.components, []);
    assert.ok(edit.url.endsWith('/channels/55/messages/99'));
    assert.ok(edit.content.includes('approved by <@1>, and it FAILED (Failed, exit code 3)'));
});

test('only requests that nobody decided in time lose their buttons, once', async () => {
    const {id: old} = await ask();
    const {id: denied} = await ask('ls');
    await decide(press(`deny:${denied}`));
    const {id: justNow} = await ask('date');
    const {id: ancient} = await ask('who');
    for (const id of [old, denied]) aws.items[id].expires_at.N = secondsAgo(100);
    aws.items[justNow].expires_at.N = secondsAgo(10);
    aws.items[ancient].expires_at.N = secondsAgo(100_000);
    aws.discord = [];
    await decide({source: 'aws.events'});
    await decide({source: 'aws.events'});
    assert.equal(aws.discord.length, 1);
    const [edit] = aws.discord;
    assert.equal(edit.method, 'PATCH');
    assert.ok(edit.url.endsWith('/channels/55/messages/99'));
    assert.match(edit.content, /expired: this did not run[^]*uptime/);
    assert.deepEqual(edit.components, []);
});

test('an edit that fails is tried again later, and does not hold up the others', async t => {
    t.mock.method(console, 'error', () => {});
    for (const {id} of [await ask(), await ask()]) aws.items[id].expires_at.N = secondsAgo(100);
    aws.discord = [];
    aws.discordStatus = 429;
    await decide({source: 'aws.events'});
    assert.equal(aws.discord.length, 2);
    aws.discordStatus = 200;
    await decide({source: 'aws.events'});
    await decide({source: 'aws.events'});
    assert.equal(aws.discord.length, 4);
});

test("Discord's own check gets its answer", async () => {
    assert.deepEqual(JSON.parse(await answer(signed('{"type":1}'))), {type: 1});
});

test('the script logs and runs the command unchanged', () => {
    for (const command of [`echo 'a  b' "$HOME" $(id -u)`, "one\ntwo '\\n' %s"]) {
        // Print the arguments instead of using them: runuser needs root, and the directory is only on the node.
        const stub = script(command)
            .replace('cd /home/ubuntu/infra || exit 1\n', '')
            .replace('exec runuser', 'printf "<%s>"');
        const output = execFileSync('sh', ['-c', stub], {encoding: 'utf8'});
        assert.ok(output.startsWith(`+ ${command}\n`));
        assert.ok(output.endsWith(`<bash><-c><${command}>`));
    }
});
