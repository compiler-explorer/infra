import {test} from 'node:test';
import assert from 'node:assert/strict';
import {DeleteItemCommand, DynamoDBClient, QueryCommand, ScanCommand} from '@aws-sdk/client-dynamodb';
import {ApiGatewayManagementApiClient, PostToConnectionCommand} from '@aws-sdk/client-apigatewaymanagementapi';
import {handler} from './events-sendmessage.js';

const baseContext = {domainName: 'example.com', stage: 'prod', connectionId: 'sender-conn'};

function event(body) {
    return {requestContext: baseContext, body};
}

function gone() {
    return Object.assign(new Error('Gone'), {$metadata: {httpStatusCode: 410}});
}

test('a subscribe message stores the subscription and returns 200', async t => {
    const calls = [];
    t.mock.method(DynamoDBClient.prototype, 'send', async cmd => {
        calls.push(cmd);
        return {};
    });
    const res = await handler(event('subscribe: guid-sub'));
    assert.equal(res.statusCode, 200);
    assert.ok(calls.some(c => c.input?.Item?.connectionId?.S === 'sender-conn#guid-sub'));
});

test('a plain subscribe message gets no reply', async t => {
    t.mock.method(DynamoDBClient.prototype, 'send', async () => ({}));
    const posted = [];
    t.mock.method(ApiGatewayManagementApiClient.prototype, 'send', async cmd => {
        posted.push(cmd);
        return {};
    });
    const res = await handler(event('subscribe: guid-quiet'));
    assert.equal(res.statusCode, 200);
    assert.equal(posted.length, 0);
});

test('a subscribe-with-ack message stores the subscription, then acknowledges it', async t => {
    const order = [];
    t.mock.method(DynamoDBClient.prototype, 'send', async cmd => {
        if (cmd.input?.Item?.connectionId?.S === 'sender-conn#guid-ack') order.push('stored');
        return {};
    });
    const posted = [];
    t.mock.method(ApiGatewayManagementApiClient.prototype, 'send', async cmd => {
        order.push('acked');
        posted.push(cmd);
        return {};
    });
    const res = await handler(event('subscribe-with-ack: guid-ack'));
    assert.equal(res.statusCode, 200);
    assert.deepEqual(order, ['stored', 'acked']);
    assert.equal(posted[0].input.ConnectionId, 'sender-conn');
    assert.equal(posted[0].input.Data, 'subscribed: guid-ack');
});

test('a subscribe-with-ack message is not acknowledged when the subscription cannot be stored', async t => {
    t.mock.method(DynamoDBClient.prototype, 'send', async () => {
        throw new Error('dynamo down');
    });
    const posted = [];
    t.mock.method(ApiGatewayManagementApiClient.prototype, 'send', async cmd => {
        posted.push(cmd);
        return {};
    });
    const res = await handler(event('subscribe-with-ack: guid-fail'));
    assert.equal(res.statusCode, 501);
    assert.equal(posted.length, 0);
});

test('an object message relays to subscribers and returns 200', async t => {
    t.mock.method(DynamoDBClient.prototype, 'send', async cmd => {
        if (cmd instanceof QueryCommand) {
            return {Items: [{connectionId: {S: 'listener-conn#guid-relay'}}], Count: 1};
        }
        return {};
    });
    const posted = [];
    t.mock.method(ApiGatewayManagementApiClient.prototype, 'send', async cmd => {
        posted.push(cmd);
        return {};
    });
    const res = await handler(event(JSON.stringify({guid: 'guid-relay', code: '42'})));
    assert.equal(res.statusCode, 200);
    assert.equal(posted.length, 1);
    assert.ok(posted[0] instanceof PostToConnectionCommand);
    assert.equal(posted[0].input.ConnectionId, 'listener-conn');
});

test('an object message with no subscribers returns 501', async t => {
    t.mock.method(DynamoDBClient.prototype, 'send', async cmd => {
        if (cmd instanceof QueryCommand) {
            return {Items: [], Count: 0};
        }
        return {};
    });
    t.mock.method(ApiGatewayManagementApiClient.prototype, 'send', async () => ({}));
    const res = await handler(event(JSON.stringify({guid: 'guid-empty', code: '42'})));
    assert.equal(res.statusCode, 501);
});

test('a ping message replies with pong to the sender', async t => {
    const posted = [];
    t.mock.method(DynamoDBClient.prototype, 'send', async () => ({}));
    t.mock.method(ApiGatewayManagementApiClient.prototype, 'send', async cmd => {
        posted.push(cmd);
        return {};
    });
    const res = await handler(event('ping'));
    assert.equal(res.statusCode, 200);
    assert.equal(posted.length, 1);
    assert.equal(posted[0].input.ConnectionId, 'sender-conn');
    assert.equal(posted[0].input.Data, 'pong');
});

test('an unknown text message is echoed back to the sender', async t => {
    const posted = [];
    t.mock.method(DynamoDBClient.prototype, 'send', async () => ({}));
    t.mock.method(ApiGatewayManagementApiClient.prototype, 'send', async cmd => {
        posted.push(cmd);
        return {};
    });
    const res = await handler(event('hello there'));
    assert.equal(res.statusCode, 200);
    assert.equal(posted.length, 1);
    assert.equal(posted[0].input.ConnectionId, 'sender-conn');
    assert.equal(posted[0].input.Data, 'unknown text message');
});

test("a 410 from a relay doesn't delete the connection's subscriptions", async t => {
    const deletes = [];
    t.mock.method(DynamoDBClient.prototype, 'send', async cmd => {
        if (cmd instanceof QueryCommand) {
            return {Items: [{connectionId: {S: 'listener-conn#guid-gone'}}], Count: 1};
        }
        if (cmd instanceof DeleteItemCommand || cmd instanceof ScanCommand) deletes.push(cmd);
        return {};
    });
    let attempts = 0;
    t.mock.method(ApiGatewayManagementApiClient.prototype, 'send', async () => {
        attempts++;
        throw gone();
    });
    const res = await handler(event(JSON.stringify({guid: 'guid-gone', code: '42'})));
    assert.equal(res.statusCode, 200);
    assert.equal(attempts, 2, 'tried once more, then given up');
    assert.deepEqual(deletes, []);
});

test('a relay that gets a 410 is delivered by the retry', async t => {
    t.mock.method(DynamoDBClient.prototype, 'send', async cmd =>
        cmd instanceof QueryCommand ? {Items: [{connectionId: {S: 'listener-conn#guid-retry'}}], Count: 1} : {},
    );
    const posted = [];
    t.mock.method(ApiGatewayManagementApiClient.prototype, 'send', async cmd => {
        posted.push(cmd);
        if (posted.length === 1) throw gone();
        return {};
    });
    const res = await handler(event(JSON.stringify({guid: 'guid-retry', code: '42'})));
    assert.equal(res.statusCode, 200);
    assert.deepEqual(
        posted.map(c => c.input.ConnectionId),
        ['listener-conn', 'listener-conn'],
    );
});

test('an ack that gets a 410 is delivered by the retry', async t => {
    t.mock.method(DynamoDBClient.prototype, 'send', async cmd =>
        cmd instanceof QueryCommand ? {Items: [{senderConnectionId: {S: 'worker-conn'}}]} : {},
    );
    const posted = [];
    t.mock.method(ApiGatewayManagementApiClient.prototype, 'send', async cmd => {
        posted.push(cmd);
        if (posted.length === 1) throw gone();
        return {};
    });
    const res = await handler(event('ack: guid-ack-retry'));
    assert.equal(res.statusCode, 200);
    assert.deepEqual(
        posted.map(c => c.input.ConnectionId),
        ['worker-conn', 'worker-conn'],
    );
});

function lookupFailure() {
    const message = 'getaddrinfo EBUSY example.com';
    return Object.assign(new Error(message), {code: 'EBUSY', syscall: 'getaddrinfo', $metadata: {attempts: 1}});
}

// Runs setTimeout callbacks at once, and returns the delays that were asked for.
function skipDelays(t) {
    const delays = [];
    t.mock.method(globalThis, 'setTimeout', (callback, ms) => {
        delays.push(ms);
        setImmediate(callback);
    });
    return delays;
}

test('a post whose hostname lookup fails is retried', async t => {
    t.mock.method(DynamoDBClient.prototype, 'send', async () => ({}));
    const delays = skipDelays(t);
    let attempts = 0;
    t.mock.method(ApiGatewayManagementApiClient.prototype, 'send', async () => {
        attempts++;
        if (attempts < 3) throw lookupFailure();
        return {};
    });
    const res = await handler(event('subscribe-with-ack: guid-dns'));
    assert.equal(res.statusCode, 200);
    assert.equal(attempts, 3);
    assert.deepEqual(delays, [250, 500]);
});

test('a post gives up when the hostname lookup keeps failing', async t => {
    const delays = skipDelays(t);
    let attempts = 0;
    t.mock.method(ApiGatewayManagementApiClient.prototype, 'send', async () => {
        attempts++;
        throw lookupFailure();
    });
    const res = await handler(event('ping'));
    assert.equal(res.statusCode, 501);
    assert.equal(attempts, 5);
    assert.ok(delays.reduce((total, ms) => total + ms, 0) < 5000);
});

test('a post that fails after the lookup is not retried', async t => {
    let attempts = 0;
    t.mock.method(ApiGatewayManagementApiClient.prototype, 'send', async () => {
        attempts++;
        throw Object.assign(new Error('Forbidden'), {$metadata: {httpStatusCode: 403}});
    });
    const res = await handler(event('ping'));
    assert.equal(res.statusCode, 501);
    assert.equal(attempts, 1);
});
