import {ApiGatewayManagementApiClient, PostToConnectionCommand} from '@aws-sdk/client-apigatewaymanagementapi';
import {EventsConnections} from './events-connections.js';

// API Gateway sometimes answers 410 for a connection that is still open and goes on using it, so a 410 is not proof of
// a disconnect. A message that gets one is tried once more after this delay. Subscriptions are never removed on a 410:
// $disconnect removes them when the connection really closes, and they expire anyway.
const GONE_RETRY_DELAY_MS = 200;

// Looking up the events API's hostname can fail for a few seconds at a time. Nothing has been sent at that point, so
// the post can safely be repeated. These delays add up to less than the 5 seconds ce-router waits for a subscription.
const LOOKUP_RETRY_DELAYS_MS = [250, 500, 1000, 2000];

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function post_retrying_lookups(apiGwClient, connectionId, postData) {
    for (const delay of LOOKUP_RETRY_DELAYS_MS) {
        try {
            return await apiGwClient.send(new PostToConnectionCommand({ConnectionId: connectionId, Data: postData}));
        } catch (e) {
            if (e.syscall !== 'getaddrinfo') throw e;
            // eslint-disable-next-line no-console
            console.warn(`PostToConnection to ${connectionId} failed (${e.message}), retrying in ${delay}ms`);
            await sleep(delay);
        }
    }
    return apiGwClient.send(new PostToConnectionCommand({ConnectionId: connectionId, Data: postData}));
}

// Returns false on a 410, and throws any other error.
async function post_to_connection(apiGwClient, connectionId, postData) {
    try {
        await post_retrying_lookups(apiGwClient, connectionId, postData);
        return true;
    } catch (e) {
        if (e.$metadata?.httpStatusCode === 410 || e.statusCode === 410) {
            // eslint-disable-next-line no-console
            console.warn(`PostToConnection to ${connectionId} got a 410 (GoneException)`);
            return false;
        }
        // eslint-disable-next-line no-console
        console.error(e);
        throw e;
    }
}

async function send_message(apiGwClient, connectionId, postData) {
    if (await post_to_connection(apiGwClient, connectionId, postData)) return true;

    await sleep(GONE_RETRY_DELAY_MS);
    const delivered = await post_to_connection(apiGwClient, connectionId, postData);
    // eslint-disable-next-line no-console
    console.info(`Retry after a 410 to ${connectionId} ${delivered ? 'succeeded' : 'got another 410'}`);
    return delivered;
}

async function relay_request(apiGwClient, guid, data, rawData = null) {
    // eslint-disable-next-line no-console
    console.info(`Subscriber lookup start for GUID: ${guid}`);
    const subscribers = await EventsConnections.subscribers(guid);
    // eslint-disable-next-line no-console
    console.info(`Subscriber lookup end for GUID: ${guid}, found ${subscribers.Count} subscribers`);

    if (subscribers.Count === 0) throw new Error('No listeners for ' + guid);

    // eslint-disable-next-line no-console
    console.info(`Message relay start for GUID: ${guid} to ${subscribers.Count} subscribers`);
    // Use raw data if provided (avoids re-stringification), otherwise stringify the parsed object
    const postData = rawData || JSON.stringify(data);

    for (let idx = 0; idx < subscribers.Count; idx++) {
        const sub = subscribers.Items[idx];

        await send_message(apiGwClient, sub.connectionId.S, postData);
    }
    // eslint-disable-next-line no-console
    console.info(`Message relay end for GUID: ${guid}`);
}

async function handle_ack_message(apiGwClient, connectionId, guid) {
    // eslint-disable-next-line no-console
    console.info(`Processing ack for GUID: ${guid} from connection ${connectionId}`);

    const senderConnectionId = await EventsConnections.getGuidSender(guid);

    if (!senderConnectionId) {
        // eslint-disable-next-line no-console
        console.warn(`No sender found for GUID: ${guid} - TODO: handle missing sender`);
        // TODO: Add logic to handle missing/disconnected senders
        // For now, just log the issue for future consideration
        return;
    }

    // eslint-disable-next-line no-console
    console.info(`Relaying ack for GUID: ${guid} to sender ${senderConnectionId}`);

    const ackMessage = JSON.stringify({
        type: 'ack',
        guid: guid,
        acknowledgedBy: connectionId,
    });

    const success = await send_message(apiGwClient, senderConnectionId, ackMessage);

    if (success) {
        // eslint-disable-next-line no-console
        console.info(`Successfully sent ack for GUID: ${guid} to sender ${senderConnectionId}`);
    } else {
        // eslint-disable-next-line no-console
        console.warn(`Failed to send ack for GUID: ${guid} - sender ${senderConnectionId} disconnected - TODO: handle`);
        // TODO: Add logic to handle disconnected senders
    }
}

async function subscribe(connectionId, subscription) {
    // eslint-disable-next-line no-console
    console.info(`Processing subscription for ${subscription} on connection ${connectionId}`);

    try {
        await EventsConnections.update(connectionId, subscription);
        // eslint-disable-next-line no-console
        console.info(`Successfully subscribed ${connectionId} to ${subscription}`);
    } catch (error) {
        // eslint-disable-next-line no-console
        console.error(`Failed to subscribe ${connectionId} to ${subscription}:`, error);
        throw error;
    }
}

async function handle_text_message(apiGwClient, connectionId, message) {
    if (message.startsWith('subscribe: ')) {
        await subscribe(connectionId, message.substring(11));
    } else if (message.startsWith('subscribe-with-ack: ')) {
        // A requester that asks for the acknowledgement waits for it before queueing its job, so the subscription
        // is stored before the worker can answer. Plain "subscribe: " gets no reply, because older requesters take
        // any frame they receive to be their result.
        const subscription = message.substring(20);
        await subscribe(connectionId, subscription);
        await send_message(apiGwClient, connectionId, `subscribed: ${subscription}`);
    } else if (message.startsWith('unsubscribe: ')) {
        const subscription = message.substring(13); // Currently unused, kept for future use
        await EventsConnections.unsubscribe(connectionId, subscription);
    } else if (message.startsWith('ack: ')) {
        const guid = message.substring(5);
        await handle_ack_message(apiGwClient, connectionId, guid);
    } else if (message === 'ping') {
        await send_message(apiGwClient, connectionId, 'pong');
    } else {
        await send_message(apiGwClient, connectionId, 'unknown text message');
    }
}

async function handle_object_message(apiGwClient, connectionId, message, rawMessage) {
    if (message.guid) {
        // Track the sender of this GUID for potential acks
        await EventsConnections.trackGuidSender(message.guid, connectionId);

        await relay_request(apiGwClient, message.guid, message, rawMessage);
    } else {
        // eslint-disable-next-line no-console
        console.warn('Received object message without guid:', rawMessage);
        await send_message(apiGwClient, connectionId, 'unknown object message');
    }
}

// Cache API Gateway client across Lambda invocations for better performance
let cachedApiGwClient = null;
let cachedEndpoint = null;

export const handler = async event => {
    const currentEndpoint = `https://${event.requestContext.domainName}/${event.requestContext.stage}`;

    // Reuse client if same endpoint, create new one if endpoint changes
    if (!cachedApiGwClient || cachedEndpoint !== currentEndpoint) {
        cachedApiGwClient = new ApiGatewayManagementApiClient({
            apiVersion: '2018-11-29',
            endpoint: currentEndpoint,
        });
        cachedEndpoint = currentEndpoint;
    }

    const apiGwClient = cachedApiGwClient;

    try {
        if (typeof event.body === 'string' && !event.body.startsWith('{')) {
            await handle_text_message(apiGwClient, event.requestContext.connectionId, event.body);
        } else {
            // Parse once to get the guid, but pass the raw string to avoid re-stringification
            const parsedBody = JSON.parse(event.body);
            await handle_object_message(apiGwClient, event.requestContext.connectionId, parsedBody, event.body);
        }
    } catch (e) {
        // eslint-disable-next-line no-console
        console.error(e);
        return {statusCode: 501, body: e.message};
    }

    return {statusCode: 200, body: 'Data sent.'};
};
