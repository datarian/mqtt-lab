from mqtt_lab.db import create_db_connection
from mqtt_lab.subscriber import create_mqtt_subscriber



def main():
    db_connection = create_db_connection()
    subscriber = create_mqtt_subscriber(conn=db_connection)
    subscriber.loop_forever()
    
if __name__ == "__main__":
    main()