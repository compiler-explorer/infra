import {DeleteItemCommand, DynamoDBClient, PutItemCommand, QueryCommand, ScanCommand} from '@aws-sdk/client-dynamodb';
import {config} from './config.js';

// Optimized DynamoDB client configuration for production performance
const ddbClient = new DynamoDBClient({
    region: config.region,
    maxAttempts: 3, // Increased retries for better reliability
    requestHandler: {
        connectionTimeout: 500, // Faster connection setup
        socketTimeout: 1500, // Reduced socket timeout for faster failures
        connectionPoolSize: 10, // Pool connections for better performance
    },
    // Enable keep-alive for connection reuse
    httpOptions: {
        keepAlive: true,
        keepAliveMsecs: 30000, // 30 seconds keep-alive
    },
});

// In-memory caches for the life of a warm container. Each entry expires along with the DynamoDB row it mirrors,
// because the clean-up that would otherwise remove it ($disconnect, or an unsubscribe) usually runs somewhere else.
// Map<"connectionId:subscription", {value: true, expiresAt}>
const subscriptionCache = new Map();
// Map<guid, {value: connectionId, expiresAt}>
const guidSenderCache = new Map();

const GSI_RETRY_DELAYS_MS = [50, 150];

// A subscription belongs to one in-flight compilation, not to the connection, so it expires rather than leaking when
// the unsubscribe never arrives. It must outlast ce-router's longest wait for a result (ASYNC_TIMEOUT_SECONDS).
export const SUBSCRIPTION_TTL_SECONDS = 900;
export const GUID_SENDER_TTL_SECONDS = 60;

// Every entry in a cache has the same lifetime, and a refreshed key is moved to the end, so a Map's insertion order is
// also expiry order and eviction can stop at the first live entry.
function cachePut(cache, key, value, ttlSeconds) {
    cache.delete(key);
    cache.set(key, {value, expiresAt: Date.now() + ttlSeconds * 1000});
}

function evictExpired(cache) {
    const now = Date.now();
    for (const [key, entry] of cache) {
        if (entry.expiresAt > now) break;
        cache.delete(key);
    }
}

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

export class EventsConnections {
    static async subscribers(subscription) {
        // Check cache first - find all connectionIds with this subscription
        evictExpired(subscriptionCache);
        const cachedConnections = [];
        for (const entry of subscriptionCache.keys()) {
            if (entry.endsWith(`:${subscription}`)) {
                const connectionId = entry.split(':')[0];
                cachedConnections.push({connectionId: {S: connectionId}});
            }
        }

        // Always query DynamoDB to ensure cross-container consistency
        // Cache is used as optimization but not relied upon for correctness
        // eslint-disable-next-line no-console
        console.info(`DynamoDB query start for subscription: ${subscription}`);
        const queryCommand = new QueryCommand({
            TableName: config.connections_table,
            IndexName: 'SubscriptionIndex',
            KeyConditionExpression: '#subscription = :subscription',
            ProjectionExpression: 'connectionId',
            ExpressionAttributeNames: {
                '#subscription': 'subscription',
            },
            ExpressionAttributeValues: {
                ':subscription': {
                    S: subscription,
                },
            },
        });

        let result = await ddbClient.send(queryCommand);

        // The GSI is eventually consistent, so a subscription written moments ago may not be
        // visible yet. Give it a couple of chances before concluding nobody is listening.
        if (result.Count === 0) {
            for (const delay of GSI_RETRY_DELAYS_MS) {
                await sleep(delay);
                result = await ddbClient.send(queryCommand);
                if (result.Count > 0) break;
            }
        }
        // eslint-disable-next-line no-console
        console.info(`DynamoDB query end for subscription: ${subscription}, found ${result.Count} items`);

        // Update cache with results from DynamoDB
        if (result.Items) {
            for (const item of result.Items) {
                // Extract actual connection ID from composite key (connectionId#subscription)
                const actualConnectionId = item.connectionId.S.split('#')[0];
                cachePut(subscriptionCache, `${actualConnectionId}:${subscription}`, true, SUBSCRIPTION_TTL_SECONDS);
            }
        }

        // Merge cached connections with DynamoDB results to handle GSI eventual consistency
        // Use a Set to avoid duplicates
        const connectionIdSet = new Set();

        // Add DynamoDB results
        if (result.Items) {
            for (const item of result.Items) {
                // Extract actual connection ID from composite key (connectionId#subscription)
                const actualConnectionId = item.connectionId.S.split('#')[0];
                connectionIdSet.add(actualConnectionId);
            }
        }

        // Add cached results to handle GSI propagation delay
        for (const conn of cachedConnections) {
            connectionIdSet.add(conn.connectionId.S);
        }

        // Convert Set back to the expected format
        const mergedItems = Array.from(connectionIdSet).map(id => ({connectionId: {S: id}}));
        if (cachedConnections.length > 0 || result.Count > 0) {
            // eslint-disable-next-line no-console
            console.info(
                `Cache: ${cachedConnections.length} items, DynamoDB: ${result.Count || 0} items, ` +
                    `Merged: ${mergedItems.length} items for ${subscription}`,
            );
        }

        // Return a result object with merged items
        return {
            Items: mergedItems,
            Count: mergedItems.length,
            ScannedCount: result.ScannedCount || 0,
        };
    }

    static async update(id, subscription) {
        // Update cache first for instant response
        evictExpired(subscriptionCache);
        cachePut(subscriptionCache, `${id}:${subscription}`, true, SUBSCRIPTION_TTL_SECONDS);

        // Use PutItem with composite key to support multiple subscriptions per connection
        // Each connection-subscription pair is stored as a separate item
        const putCommand = new PutItemCommand({
            TableName: config.connections_table,
            Item: {
                connectionId: {S: `${id}#${subscription}`},
                subscription: {S: subscription},
                ttl: {N: String(Math.floor(Date.now() / 1000) + SUBSCRIPTION_TTL_SECONDS)},
            },
        });

        try {
            await ddbClient.send(putCommand);
            return {Attributes: {connectionId: {S: id}, subscription: {S: subscription}}};
        } catch (error) {
            // eslint-disable-next-line no-console
            console.error(`Failed to update subscription in DynamoDB for ${id}:`, error);
            // Remove from cache on DynamoDB failure to maintain consistency
            subscriptionCache.delete(`${id}:${subscription}`);
            throw error;
        }
    }

    static async unsubscribe(id, subscription) {
        // Remove from cache first for instant response
        subscriptionCache.delete(`${id}:${subscription}`);

        // Delete the specific connection-subscription item from DynamoDB
        const deleteCommand = new DeleteItemCommand({
            TableName: config.connections_table,
            Key: {connectionId: {S: `${id}#${subscription}`}},
            // No condition expression - we don't care if the item exists
            // This prevents ConditionalCheckFailedException when multiple unsubscribe
            // requests are processed or item was already removed
        });

        try {
            await ddbClient.send(deleteCommand);
        } catch (error) {
            // eslint-disable-next-line no-console
            console.error(`Failed to unsubscribe ${id} from ${subscription} in DynamoDB:`, error);
            // Don't re-add to cache - prioritize fast response over consistency
        }

        // Return response indicating successful unsubscription
        return {Attributes: {connectionId: {S: id}}};
    }

    static async add(id) {
        const putCommand = new PutItemCommand({
            TableName: config.connections_table,
            Item: {
                connectionId: {
                    S: id,
                },
                ttl: {N: String(Math.floor(Date.now() / 1000) + 86400)}, // 24 hour TTL
            },
        });
        await ddbClient.send(putCommand);
    }

    static async remove(id) {
        // Remove all entries for this connection from cache first
        for (const entry of subscriptionCache.keys()) {
            if (entry.startsWith(`${id}:`)) {
                subscriptionCache.delete(entry);
            }
        }

        // Remove all GUID sender entries for this connection from cache
        for (const [guid, entry] of guidSenderCache) {
            if (entry.value === id) {
                guidSenderCache.delete(guid);
            }
        }

        // Find and delete all connection-subscription items from DynamoDB
        // Use scan with begins_with filter to find all composite keys for this connection
        const scanCommand = new ScanCommand({
            TableName: config.connections_table,
            FilterExpression: 'begins_with(connectionId, :connectionPrefix)',
            ExpressionAttributeValues: {
                ':connectionPrefix': {S: `${id}#`},
            },
            ProjectionExpression: 'connectionId',
        });

        try {
            const scanResult = await ddbClient.send(scanCommand);

            // Delete all found items
            if (scanResult.Items && scanResult.Items.length > 0) {
                const deletePromises = scanResult.Items.map(item => {
                    const deleteCommand = new DeleteItemCommand({
                        TableName: config.connections_table,
                        Key: {connectionId: {S: item.connectionId.S}},
                    });
                    return ddbClient.send(deleteCommand);
                });

                await Promise.all(deletePromises);
            }
        } catch (error) {
            // eslint-disable-next-line no-console
            console.error(`Failed to remove connection ${id} items from DynamoDB:`, error);
        }
    }

    static async trackGuidSender(guid, connectionId) {
        // Store in local cache first for instant access
        evictExpired(guidSenderCache);
        cachePut(guidSenderCache, guid, connectionId, GUID_SENDER_TTL_SECONDS);

        // Store GUID -> sender mapping with TTL as backup
        // Note: TTL requires table-level configuration in Terraform to be effective
        const putCommand = new PutItemCommand({
            TableName: config.connections_table,
            Item: {
                connectionId: {S: `guid-sender#${guid}`},
                senderConnectionId: {S: connectionId},
                ttl: {N: String(Math.floor(Date.now() / 1000) + GUID_SENDER_TTL_SECONDS)},
            },
        });

        try {
            await ddbClient.send(putCommand);
        } catch (error) {
            // eslint-disable-next-line no-console
            console.error(`Failed to track GUID sender for ${guid}:`, error);
            // Don't throw - this is non-critical tracking
        }
    }

    static async getGuidSender(guid) {
        // Check local cache first
        evictExpired(guidSenderCache);
        if (guidSenderCache.has(guid)) {
            return guidSenderCache.get(guid).value;
        }

        // Fallback to DynamoDB if not in cache
        const queryCommand = new QueryCommand({
            TableName: config.connections_table,
            KeyConditionExpression: 'connectionId = :guidSenderKey',
            ExpressionAttributeValues: {
                ':guidSenderKey': {S: `guid-sender#${guid}`},
            },
            ProjectionExpression: 'senderConnectionId',
        });

        try {
            const result = await ddbClient.send(queryCommand);
            if (result.Items && result.Items.length > 0) {
                const senderConnectionId = result.Items[0].senderConnectionId.S;
                // Cache the result for future lookups
                cachePut(guidSenderCache, guid, senderConnectionId, GUID_SENDER_TTL_SECONDS);
                return senderConnectionId;
            }
            return null;
        } catch (error) {
            // eslint-disable-next-line no-console
            console.error(`Failed to get GUID sender for ${guid}:`, error);
            return null;
        }
    }
}
