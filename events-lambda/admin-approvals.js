// Approvals for `ce admin run`. An AI agent can only ask for a command: `request` stores it and posts it on Discord
// with Approve and Deny buttons, and `decide` runs it once an admin has pressed Approve, or takes the buttons away
// after an hour. See docs/admin_run.md.
import {createHash, createPublicKey, randomUUID, verify} from 'node:crypto';
import {
    DynamoDBClient,
    GetItemCommand,
    paginateScan,
    PutItemCommand,
    UpdateItemCommand,
} from '@aws-sdk/client-dynamodb';
import {
    GetUserIdCommand,
    IdentitystoreClient,
    IsMemberInGroupsCommand,
    ResourceNotFoundException,
} from '@aws-sdk/client-identitystore';
import {
    GetCommandInvocationCommand,
    GetParametersCommand,
    ListCommandsCommand,
    SendCommandCommand,
    SSMClient,
} from '@aws-sdk/client-ssm';

const TABLE = 'admin-approvals';
// {"bot_token": ..., "public_key": ..., "channel_id": ...}, from the Discord application.
const DISCORD_PARAM = '/admin/approvals_discord_app';
// From SSO username to Discord user id.
const DISCORD_IDS_PARAM = '/admin/discord_user_ids';
const EXPIRY_SECONDS = 60 * 60;
// An Approve pressed at the last second may still be on its way to the table.
const EXPIRY_GRACE_SECONDS = 60;
// Stop trying to edit a post after a day, as someone may have deleted it.
const EXPIRE_FOR_SECONDS = 24 * 60 * 60;
// All of it has to fit in a Discord message, which can have 2,000 characters.
const MAX_COMMAND = 1500;
const MAX_LINES = 30;
const MAX_REASON = 200;
const TIMEOUT_SECONDS = 12 * 60 * 60;
const SETTLE_MS = 3000;
const SETTINGS_MS = 60_000;
const AS_UBUNTU =
    'runuser -u ubuntu -- env -i HOME=/home/ubuntu USER=ubuntu LOGNAME=ubuntu SHELL=/bin/bash LANG=C.UTF-8 ' +
    'PATH=/home/ubuntu/infra/.venv/bin:/home/ubuntu/infra/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:' +
    '/sbin:/bin:/snap/bin';

// Discord's message and interaction types
const PING = 1;
const BUTTON_PRESS = 3;
const REPLY = 4;
const UPDATE_MESSAGE = 7;
const ONLY_THEY_SEE_IT = 64;

const dynamodb = new DynamoDBClient({});
const ssm = new SSMClient({});
const identitystore = new IdentitystoreClient({});
// A retry after a lost reply could run the command twice.
const ssmOnce = new SSMClient({maxAttempts: 1});

let settings = {readAt: 0};

// Kept for a minute, so that a flood of requests to the public URL can't use up the account's Parameter Store requests.
async function discordSettings() {
    if (Date.now() - settings.readAt < SETTINGS_MS) return settings;
    const {Parameters: found} = await ssm.send(
        new GetParametersCommand({Names: [DISCORD_PARAM, DISCORD_IDS_PARAM], WithDecryption: true}),
    );
    const read = name => JSON.parse(found.find(parameter => parameter.Name === name).Value);
    settings = {app: read(DISCORD_PARAM), ids: read(DISCORD_IDS_PARAM), readAt: Date.now()};
    return settings;
}

// Whether someone is in the group whose members sign in to AWS as administrators. Read at each press, so that someone
// who has left it can't approve. If AWS can't say, this throws and the press does nothing.
async function isAdmin(name) {
    const store = {IdentityStoreId: process.env.IDENTITY_STORE_ID};
    let user;
    try {
        user = await identitystore.send(
            new GetUserIdCommand({
                ...store,
                AlternateIdentifier: {UniqueAttribute: {AttributePath: 'userName', AttributeValue: name}},
            }),
        );
    } catch (error) {
        if (error instanceof ResourceNotFoundException) return false;
        throw error;
    }
    const {Results: memberships} = await identitystore.send(
        new IsMemberInGroupsCommand({
            ...store,
            MemberId: {UserId: user.UserId},
            GroupIds: [process.env.ADMIN_GROUP_ID],
        }),
    );
    return memberships[0].MembershipExists;
}

async function callDiscord(app, method, path, body) {
    const response = await fetch(`https://discord.com/api/v10${path}`, {
        method,
        headers: {
            Authorization: `Bot ${app.bot_token}`,
            'Content-Type': 'application/json',
            // Discord asks bots to say who they are in this form.
            'User-Agent': 'DiscordBot (https://github.com/compiler-explorer/infra, 1)',
        },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(10_000),
    });
    if (!response.ok) throw new Error(`Discord answered HTTP ${response.status}`);
    return response.json();
}

// Why a command can't be approved, if it can't. What an admin sees must be exactly what runs.
export function problemWith(command) {
    if (typeof command !== 'string' || !command.trim()) return 'There is no command to run';
    if (command.length > MAX_COMMAND || command.split('\n').length > MAX_LINES)
        return `Discord can't show a command of over ${MAX_COMMAND} characters or ${MAX_LINES} lines`;
    if (!/^[\n -~]*$/.test(command)) return 'The command can only contain printable ASCII characters and newlines';
    if (command.includes('```')) return "The command can't contain ```, which would end its code block on Discord";
    if (command.includes('{{')) return "Systems Manager would try to expand '{{', so the command can't contain it";
    return null;
}

const ownerOf = agent => agent.replace(/-agent$/, '');
const mention = (name, ids) => (ids[name] ? `<@${ids[name]}>` : `**${name}**`);

export function content(item, status, ids) {
    return (
        `${mention(ownerOf(item.agent.S), ids)}'s agent (${item.where.S}) ${status}. Reason: \`${item.reason.S}\`\n` +
        `\`\`\`\n${item.command.S}\n\`\`\``
    );
}

// Goes in the buttons, which Discord sends back with a press, so that what runs has to be what was shown.
const digest = command => createHash('sha256').update(command).digest('base64url');

function button(label, style, custom_id) {
    return {type: 2, label, style, custom_id};
}

// Agents invoke this through an alias named after their own AWS user, which is all their permissions allow. So the
// alias says who is asking.
export async function request({command, reason, where}, context) {
    const problem = problemWith(command);
    if (problem) return {error: problem};
    const agent = context.invokedFunctionArn.split(':')[7];
    if (!agent) return {error: 'This has to be invoked through the alias of an agent'};
    const now = Math.floor(Date.now() / 1000);
    const id = randomUUID();
    const item = {
        id: {S: id},
        agent: {S: agent},
        where: {S: where === 'cloud' ? 'cloud' : 'local'},
        reason: {
            S:
                String(reason)
                    .replaceAll(/[^ -~]|`/g, ' ')
                    .trim()
                    .slice(0, MAX_REASON) || 'none given',
        },
        command: {S: command},
        requested_at: {N: String(now)},
        expires_at: {N: String(now + EXPIRY_SECONDS)},
        state: {S: 'pending'},
    };
    const {app, ids} = await discordSettings();
    const owner = ids[ownerOf(agent)];
    await dynamodb.send(new PutItemCommand({TableName: TABLE, Item: item}));
    const message = {
        content: content(item, 'asks to run this on the admin node', ids),
        allowed_mentions: {users: owner ? [owner] : []},
        components: [
            {
                type: 1,
                components: [
                    button('Approve', 3, `approve:${id}:${digest(command)}`),
                    button('Deny', 4, `deny:${id}:${digest(command)}`),
                ],
            },
        ],
    };
    try {
        const {id: messageId} = await callDiscord(app, 'POST', `/channels/${app.channel_id}/messages`, message);
        await update(id, {channel_id: app.channel_id, message_id: messageId});
    } catch (error) {
        // It may be on Discord all the same, so make sure that its buttons do nothing.
        const pending = {expression: '#state = :pending', values: {':pending': {S: 'pending'}}};
        try {
            await update(id, {state: 'failed'}, pending);
        } catch (updateError) {
            // Someone has already pressed one, so it was posted.
            if (updateError.name === 'ConditionalCheckFailedException') return {id};
            throw updateError;
        }
        throw error;
    }
    return {id};
}

const quote = text => `'${text.replaceAll("'", `'"'"'`)}'`;

export function script(command) {
    return [
        'cd /home/ubuntu/infra || exit 1',
        String.raw`printf '%s\n' ${quote(`+ ${command}`)}`,
        `exec ${AS_UBUNTU} bash -c ${quote(command)} </dev/null`,
    ].join('\n');
}

export function isFromDiscord(headers, body, publicKey) {
    const signature = Buffer.from(headers['x-signature-ed25519'] ?? '', 'hex');
    // Node only takes a raw Ed25519 key with the standard prefix that says what it is.
    const key = createPublicKey({
        key: Buffer.concat([Buffer.from('302a300506032b6570032100', 'hex'), Buffer.from(publicKey, 'hex')]),
        format: 'der',
        type: 'spki',
    });
    return verify(null, Buffer.from((headers['x-signature-timestamp'] ?? '') + body), key, signature);
}

async function update(id, values, condition = {}) {
    const names = Object.keys(values);
    return dynamodb.send(
        new UpdateItemCommand({
            TableName: TABLE,
            Key: {id: {S: id}},
            UpdateExpression: `SET ${names.map(name => `#${name} = :${name}`).join(', ')}`,
            ExpressionAttributeNames: Object.fromEntries(names.map(name => [`#${name}`, name])),
            ExpressionAttributeValues: {
                ...Object.fromEntries(names.map(name => [`:${name}`, {S: values[name]}])),
                ...condition.values,
            },
            ConditionExpression: condition.expression,
            ReturnValues: 'ALL_NEW',
        }),
    );
}

const reply = data => ({statusCode: 200, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)});
const tellPresser = text => reply({type: REPLY, data: {content: text, flags: ONLY_THEY_SEE_IT}});

async function readItem(id) {
    const {Item: item} = await dynamodb.send(
        new GetItemCommand({TableName: TABLE, Key: {id: {S: id}}, ConsistentRead: true}),
    );
    return item;
}

// The post of a request that can't be approved any more, without its buttons
const expired = (item, ids) => ({
    content: content(item, 'asked to run this on the admin node, but the request expired: this did not run', ids),
    components: [],
    allowed_mentions: {parse: []},
});

async function start(item) {
    const {Command: started} = await ssmOnce.send(
        new SendCommandCommand({
            InstanceIds: [process.env.ADMIN_NODE],
            DocumentName: 'AWS-RunShellScript',
            // How the end of the command is matched to its message
            Comment: item.id.S,
            Parameters: {commands: [script(item.command.S)], executionTimeout: [String(TIMEOUT_SECONDS)]},
            // How long to wait for the node to pick the command up
            TimeoutSeconds: 60,
            CloudWatchOutputConfig: {CloudWatchLogGroupName: '/ce/admin-run', CloudWatchOutputEnabled: true},
        }),
    );
    return started.CommandId;
}

async function pressed(interaction, ids) {
    const user = (interaction.member?.user ?? interaction.user).id;
    const approver = Object.keys(ids).find(name => ids[name] === user);
    if (!approver || !(await isAdmin(approver))) return tellPresser("You can't approve commands.");
    const [action, id, shown] = interaction.data.custom_id.split(':');
    const approved = action === 'approve';

    let item;
    try {
        // Only the first press counts, and only in time.
        const updated = await update(
            id,
            {
                state: approved ? 'approved' : 'denied',
                decided_by: approver,
                channel_id: interaction.channel_id,
                message_id: interaction.message.id,
            },
            {
                expression: '#state = :pending AND expires_at > :now',
                values: {':pending': {S: 'pending'}, ':now': {N: String(Math.floor(Date.now() / 1000))}},
            },
        );
        item = updated.Attributes;
    } catch (error) {
        if (error.name !== 'ConditionalCheckFailedException') throw error;
        const old = await readItem(id);
        if (old && !old.decided_by) return reply({type: UPDATE_MESSAGE, data: expired(old, ids)});
        return tellPresser('This was already decided. Your press did nothing.');
    }

    let status = `was refused by ${mention(approver, ids)}: this did not run`;
    if (approved) {
        status = `is running this on the admin node, approved by ${mention(approver, ids)}`;
        try {
            if (digest(item.command.S) !== shown)
                throw Object.assign(new Error('Not the command that was shown'), {name: 'CommandChanged'});
            await update(id, {command_id: await start(item)});
        } catch (error) {
            // eslint-disable-next-line no-console
            console.error(error);
            await update(id, {state: 'failed'});
            status = `had approval from ${mention(approver, ids)}, but this MAY NOT HAVE STARTED (${error.name})`;
        }
    }
    return reply({
        type: UPDATE_MESSAGE,
        data: {content: content(item, status, ids), components: [], allowed_mentions: {parse: []}},
    });
}

async function finished({'command-id': commandId}) {
    const {Commands: commands} = await ssm.send(new ListCommandsCommand({CommandId: commandId}));
    const [command] = commands;
    // Agents can send commands to another instance, with any comment.
    if (command.InstanceIds.join(',') !== process.env.ADMIN_NODE || !command.Comment) return;
    // Let the button press be recorded, and its answer arrive, or it would replace this.
    await new Promise(resolve => setTimeout(resolve, SETTLE_MS));
    const item = await readItem(command.Comment);
    // Anyone who can run commands can set any comment. The id is missing if it couldn't be recorded.
    if (!item || !['approved', 'failed'].includes(item.state.S)) return;
    if (item.command_id && item.command_id.S !== commandId) return;
    const {ResponseCode: exitCode, StatusDetails: details} = await ssm.send(
        new GetCommandInvocationCommand({CommandId: commandId, InstanceId: process.env.ADMIN_NODE}),
    );
    const {app, ids} = await discordSettings();
    const result = exitCode === 0 ? 'it worked' : `it FAILED (${details}, exit code ${exitCode})`;
    const status = `ran this on the admin node, approved by ${mention(item.decided_by.S, ids)}, and ${result}`;
    await callDiscord(app, 'PATCH', `/channels/${item.channel_id.S}/messages/${item.message_id.S}`, {
        content: content(item, status, ids),
        // Still there if the answer to the button press was too slow for Discord
        components: [],
        allowed_mentions: {parse: []},
    });
}

async function expireOld() {
    const now = Math.floor(Date.now() / 1000);
    const pages = paginateScan(
        {client: dynamodb},
        {
            TableName: TABLE,
            ConsistentRead: true,
            FilterExpression:
                '#state = :pending AND expires_at BETWEEN :oldest AND :newest ' +
                'AND attribute_exists(message_id) AND attribute_not_exists(post)',
            ExpressionAttributeNames: {'#state': 'state'},
            ExpressionAttributeValues: {
                ':pending': {S: 'pending'},
                ':oldest': {N: String(now - EXPIRE_FOR_SECONDS)},
                ':newest': {N: String(now - EXPIRY_GRACE_SECONDS)},
            },
        },
    );
    const {app, ids} = await discordSettings();
    for await (const {Items: items} of pages) {
        for (const item of items) {
            const path = `/channels/${item.channel_id.S}/messages/${item.message_id.S}`;
            try {
                await callDiscord(app, 'PATCH', path, expired(item, ids));
                await update(item.id.S, {post: 'expired'});
            } catch (error) {
                // The next call tries again, and the others needn't wait for that.
                // eslint-disable-next-line no-console
                console.error(error);
            }
        }
    }
}

// Gets button presses from Discord, through a public URL, and from EventBridge the ends of commands and a regular call
// to expire old requests. A request to the URL can't look like an EventBridge event, as everything the sender controls
// is inside its headers and body.
export async function decide(event) {
    if (event.source === 'aws.events') return expireOld();
    if (event.source === 'aws.ssm') return finished(event.detail);

    const body = event.isBase64Encoded ? Buffer.from(event.body, 'base64').toString() : (event.body ?? '');
    const {app, ids} = await discordSettings();
    if (!isFromDiscord(event.headers, body, app.public_key)) return {statusCode: 401, body: 'Bad signature'};
    const interaction = JSON.parse(body);
    if (interaction.type === PING) return reply({type: PING});
    if (interaction.type === BUTTON_PRESS) return pressed(interaction, ids);
    return {statusCode: 400, body: 'Unexpected interaction'};
}
